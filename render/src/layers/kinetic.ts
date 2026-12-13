/**
 * Kinetic captions: words appear one by one, and one key word is split out on
 * its own line in the accent at roughly twice the size (Kris, 2026-11-18:
 * punch word ~2x, its own entrance on a downbeat).
 *
 * Pure so the choice of key word and the entrance curve are unit tested
 * without a Remotion frame.
 */

import type {Caption} from "../types";

/** Words that are long enough to qualify but never carry the point. */
export const STOP_WORDS: ReadonlySet<string> = new Set([
  "the", "and", "that", "this", "with", "from", "have", "your", "what", "when",
  "then", "them", "they", "into", "just", "like", "will", "would", "there",
  "their", "about", "been", "were",
]);

/**
 * Which word of a cue is the key word, or -1 when none qualifies.
 *
 * A number wins outright -- "8:32" or "20" is almost always the point of the
 * line. Otherwise the longest word of at least four letters that is not a stop
 * word, earliest on ties. Punctuation is ignored for judging: "minutes," is a
 * seven-letter word, and "thirty-two" a nine-letter one.
 */
export function keyWordIndex(words: string[]): number {
  const stripped = words.map((w) => w.replace(/[^\p{L}\p{N}]/gu, ""));
  const numeric = stripped.findIndex((w) => /\d/.test(w));
  if (numeric !== -1) return numeric;

  let best = -1;
  let bestLength = 0;
  stripped.forEach((word, index) => {
    const letters = word.replace(/[^\p{L}]/gu, "").length;
    if (letters < 4 || STOP_WORDS.has(word.toLowerCase())) return;
    if (letters > bestLength) {
      best = index;
      bestLength = letters;
    }
  });
  return best;
}

/**
 * How far a word is through its entrance at `time` (seconds).
 *
 * Linear on purpose: the curve's shape comes from what it drives (a spring
 * for the key word, a short rise for the rest). `enterMs` 0 is instant.
 */
export function wordState(
  time: number,
  start: number,
  enterMs: number,
): {opacity: number; progress: number} {
  if (time < start) return {opacity: 0, progress: 0};
  const span = enterMs / 1000;
  if (span <= 0 || time >= start + span) return {opacity: 1, progress: 1};
  const t = (time - start) / span;
  return {opacity: t, progress: t};
}

/**
 * Split a cue into words with ESTIMATED start times.
 *
 * Fallback only. assemble.py writes measured per-word timings into
 * `caption.words`; this exists for props staged before that field, and for
 * hand-written props.
 *
 * Measured against the real sample, the estimate is wrong by up to 373ms --
 * 11.2 frames at 30fps -- so it is genuinely a last resort, not a peer.
 * Character length is not a proxy for spoken duration: "why" is short and drawn
 * out, "every" is long and fast.
 */
function estimatedWords(caption: Caption) {
  const words = caption.text.split(/\s+/).filter(Boolean);
  const span = Math.max(caption.to - caption.from, 0.001);
  const totalWeight = words.reduce((sum, w) => sum + w.length + 1, 0);
  let elapsed = 0;
  return words.map((word) => {
    const share = ((word.length + 1) / totalWeight) * span;
    const start = caption.from + elapsed;
    elapsed += share;
    return {word, start, end: caption.from + elapsed};
  });
}

export function wordsFor(caption: Caption) {
  if (caption.words && caption.words.length > 0) {
    return caption.words.map((w) => ({word: w.text, start: w.from, end: w.to}));
  }
  return estimatedWords(caption);
}

/**
 * Font size for the key word: `base * keyScale`, capped so the whole word fits
 * `maxWidth` on one line (estimated at `charWidthEm` em per character), and
 * never smaller than `base`.
 */
export function keyFontSize(
  base: number,
  keyScale: number,
  word: string,
  maxWidth: number,
  charWidthEm = 0.66,
): number {
  const fit = maxWidth / (Math.max(word.length, 1) * charWidthEm);
  return Math.max(base, Math.min(base * keyScale, fit));
}
