"""Download wild wombat photos from iNaturalist into img_staging/ for labeler.py.

Only research-grade, non-captive observations, and only photos whose own
license allows reposting with credit (CC0, CC BY, CC BY-NC by default).
Files are named 'Photo by <observer> - inaturalist <id>.<ext>' so labeler.py
adds a '(credit: <observer>)' to the alt text.

Photo ids already downloaded are kept in inaturalist_fetched.txt (commit it),
so later runs skip them even after labeler.py renames the files.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.inaturalist.org/v1/observations"
USER_AGENT = "wombat-photo-fetcher/1.0"
WOMBATS = 43001  # family Vombatidae: bare-nosed and hairy-nosed wombats
LICENSES = ["cc0", "cc-by", "cc-by-nc"]
STAGING = "img_staging"
FETCHED_LOG = "inaturalist_fetched.txt"
EXTENSIONS = {".jpg", ".jpeg", ".png"}
SECONDS_BETWEEN_REQUESTS = 1  # iNaturalist asks for at most ~1 request/second


def get(url, attempts=4):
  """GET with retries: the photo host occasionally resets connections."""
  req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
  for attempt in range(1, attempts + 1):
    try:
      with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()
    except urllib.error.HTTPError as e:
      if e.code != 429 and e.code < 500:
        raise
      err = e
    except (urllib.error.URLError, OSError) as e:
      err = e
    if attempt < attempts:
      time.sleep(5 * 2 ** (attempt - 1))
  raise err


def read_fetched():
  if not os.path.exists(FETCHED_LOG):
    return set()
  with open(FETCHED_LOG) as f:
    return {line.split()[0] for line in f if line.strip()}


def record_fetched(photo_id, obs):
  with open(FETCHED_LOG, "a") as f:
    f.write(f"{photo_id} {obs['uri']}\n")


def observer_name(obs):
  """The observer's display name, made safe for a filename."""
  user = obs["user"]
  name = (user.get("name") or "").strip() or user["login"]
  return re.sub(r"[/\\:\x00-\x1f]", " ", name).strip()


# iNaturalist annotation ids: (attribute, value). Remains are research grade too.
ALIVE_OR_DEAD, DEAD = 17, 19
EVIDENCE, ORGANISM = 22, 24  # other evidence values: scat, track, bone, burrow ("construction")...


def shows_live_wombat(obs):
  """False if annotated as dead, or as evidence (bones, scat, tracks, burrows) rather than the animal."""
  for a in obs.get("annotations", []):
    attr, value = a.get("controlled_attribute_id"), a.get("controlled_value_id")
    if (attr, value) == (ALIVE_OR_DEAD, DEAD) or (attr == EVIDENCE and value != ORGANISM):
      return False
  return True


def pick_photo(obs, licenses, min_size, fetched):
  """The observation's first licensed, big-enough photo; None if one of its photos was already fetched."""
  if not shows_live_wombat(obs):
    return None
  photos = obs.get("photos", [])
  if any(str(photo["id"]) in fetched for photo in photos):
    return None  # one photo per sighting: the rest are usually near-identical
  for photo in photos:
    dims = photo.get("original_dimensions") or {}
    if (photo.get("license_code") in licenses
        and max(dims.get("width", 0), dims.get("height", 0)) >= min_size):
      return photo
  return None


def observations(taxon, licenses, order_by, per_page=100):
  """Yield matching observations page by page, most-faved first by default."""
  page = 1
  while True:
    params = {
      "taxon_id": taxon, "quality_grade": "research", "captive": "false",
      "photos": "true", "photo_license": ",".join(licenses),
      "order_by": order_by, "order": "desc", "per_page": per_page, "page": page,
    }
    data = json.loads(get(API + "?" + urllib.parse.urlencode(params)))
    time.sleep(SECONDS_BETWEEN_REQUESTS)
    yield from data["results"]
    if page * per_page >= min(data["total_results"], 10000):  # the API stops at 10,000
      return
    page += 1


def main():
  parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
  parser.add_argument("-n", "--count", type=int, default=20, help="photos to download (default 20)")
  parser.add_argument("--taxon", type=int, default=WOMBATS, help=f"iNaturalist taxon id (default {WOMBATS}, all wombats)")
  parser.add_argument("--licenses", default=",".join(LICENSES), help="comma-separated photo licenses (default %(default)s)")
  parser.add_argument("--min-size", type=int, default=1200, help="skip photos whose longest side is smaller (default 1200px)")
  parser.add_argument("--order-by", default="votes", choices=["votes", "observed_on", "created_at"],
                      help="votes = most favorited first (default); the others are newest first")
  parser.add_argument("--dry-run", action="store_true", help="list what would be downloaded")
  args = parser.parse_args()

  licenses = args.licenses.split(",")
  fetched = read_fetched()
  os.makedirs(STAGING, exist_ok=True)
  done = 0

  for obs in observations(args.taxon, licenses, args.order_by):
    if done >= args.count:
      break
    photo = pick_photo(obs, licenses, args.min_size, fetched)
    if not photo:
      continue

    url = photo["url"].replace("/square.", "/original.")
    ext = os.path.splitext(urllib.parse.urlparse(url).path)[1].lower()
    if ext not in EXTENSIONS:
      continue
    filename = f"Photo by {observer_name(obs)} - inaturalist {obs['id']}{ext}"
    print(f"{photo['license_code']:9} {obs.get('faves_count', 0):3} faves  {filename}  ({obs.get('place_guess') or 'unknown place'})")
    if args.dry_run:
      done += 1
      continue

    try:
      data = get(url)
    except (urllib.error.URLError, OSError) as e:
      print(f"  skipped, download failed: {e}", file=sys.stderr)
      continue
    finally:
      time.sleep(SECONDS_BETWEEN_REQUESTS)
    dest = os.path.join(STAGING, filename)
    with open(dest + ".part", "wb") as f:
      f.write(data)
    os.replace(dest + ".part", dest)
    record_fetched(photo["id"], obs)
    fetched.add(str(photo["id"]))
    done += 1

  print(f"\n{done} photo(s) {'found' if args.dry_run else 'downloaded to ' + STAGING}")
  if done < args.count:
    print("Ran out of matching observations.", file=sys.stderr)


if __name__ == "__main__":
  main()
