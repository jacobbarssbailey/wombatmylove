import * as path from "node:path";
import { altTextFromPath, isVideo, listCandidates, shuffle } from "./getImage.js";
import { readPosted, recordPosted } from "./postedLog.js";

/** The parts of the Bluesky client that the posting flow depends on. */
export interface Poster {
  /** Alt texts of images in the account's recent posts. */
  recentAltTexts(): Promise<Set<string>>;
  postMedia(mediaPath: string, text: string): Promise<{ uri: string }>;
}

export type RunOptions = {
  poster: Poster;
  imageDir: string;
  listPath: string;
  dryRun?: boolean;
  text?: string;
  random?: () => number;
  log?: (...args: unknown[]) => void;
};

export type RunResult = { image: string; uri?: string };

/**
 * Select an unposted image, post it, then record it.
 *
 * Recording happens only after the post succeeds. As a second line of defence
 * (e.g. when the post succeeded but committing the list back to git failed),
 * candidates whose alt text appears in the account's recent posts are skipped
 * and back-filled into the list.
 */
export async function runOnce(opts: RunOptions): Promise<RunResult> {
  const { poster, imageDir, listPath, dryRun = false, text = "", random = Math.random, log = console.log } = opts;

  const candidates = listCandidates(imageDir, readPosted(listPath));
  log(`${candidates.length} unposted image(s) in ${imageDir}`);

  let recent = new Set<string>();
  try {
    recent = await poster.recentAltTexts();
  } catch (err) {
    log(`Warning: could not check recent feed for duplicates (${String(err)}); relying on ${listPath} only`);
  }

  const eligible = candidates.filter((file) => {
    if (!recent.has(altTextFromPath(file))) return true;
    log(`Already on Bluesky but missing from list, back-filling: ${file}`);
    if (!dryRun) recordPosted(listPath, file);
    return false;
  });

  const order = shuffle(eligible, random);
  const [chosen] = order;

  if (!chosen) {
    throw new Error(`No unposted images or videos left in ${imageDir}. Add more images (see README).`);
  }

  log("Selected image:", path.join(imageDir, chosen));

  if (dryRun) {
    log("Dry run: not posting or recording");
    return { image: path.join(imageDir, chosen) };
  }

  const post = async (file: string): Promise<RunResult> => {
    const image = path.join(imageDir, file);
    const { uri } = await poster.postMedia(image, text);
    recordPosted(listPath, file);
    log("Posted:", uri);
    return { image, uri };
  };

  if (!isVideo(chosen)) return post(chosen);

  // Bluesky's video service occasionally fails a job (e.g. pds_upload_failure on
  // 2026-12-18). Retry once, then post a photo so the day isn't lost. The video
  // stays unrecorded, so it comes up again another day.
  let videoError: unknown;
  for (let attempt = 1; attempt <= 2; attempt++) {
    try {
      return await post(chosen);
    } catch (err) {
      videoError = err;
      log(`Video upload attempt ${attempt} failed: ${String(err)}`);
    }
  }
  const fallback = order.find((file) => !isVideo(file));
  if (!fallback) throw videoError;
  log(`::warning::Video ${chosen} failed twice (${String(videoError)}); posting a photo instead`);
  log("Selected image:", path.join(imageDir, fallback));
  return post(fallback);
}
