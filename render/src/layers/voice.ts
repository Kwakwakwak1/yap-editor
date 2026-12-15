/**
 * "Voice and proof": the pure timing and look decisions behind its layers.
 *
 * Text follows the voice word for word (captions), or adds a fact the voice
 * does not say (a proof card, a bracketed key word). It never narrates the
 * picture -- that is what made the kinetic style read as machine-made.
 *
 * What is drawn WHEN comes from assemble.py (it holds his word timings); these
 * functions decide how a frame shows it, so they are tested without Remotion.
 */

import type {Segment} from "../types";

export interface TimedText {
  from: number;
  to: number;
  text: string;
}

export interface ProofCard {
  from: number;
  to: number;
  text?: string;
  number?: string;
  label?: string;
  media_asset_id?: string;
  /** A staged local path for the card's media, relative to public/. */
  media?: string;
}

export type HookHold = "first-beat" | "reel";

/**
 * The hook title's window: from frame 0 to the first cut at or after
 * `minSeconds`, or the whole reel when `hold` is "reel" or no cut comes.
 */
export function hookTitleWindow(
  segments: Segment[] | undefined,
  total: number,
  hold: HookHold | undefined,
  minSeconds = 3,
): {from: number; to: number} {
  if (hold === "reel") return {from: 0, to: total};
  const cut = (segments ?? [])
    .map((s) => s.offset)
    .filter((offset) => offset >= minSeconds - 1e-6)
    .sort((a, b) => a - b)[0];
  return {from: 0, to: cut ?? total};
}

/** The cue on screen at `time`: windows are half-open, so a swap is hard. */
export function activeCue<T extends {from: number; to: number}>(
  cues: T[] | undefined,
  time: number,
): T | null {
  return (cues ?? []).find((cue) => time >= cue.from && time < cue.to) ?? null;
}

export function bracketed(word: string): string {
  return `[ ${word} ]`;
}

/** Linear fade in from the spoken word, and out by the cue's end. */
export function keyWordOpacity(cue: TimedText, time: number, fadeMs: number): number {
  if (time < cue.from || time >= cue.to) return 0;
  const fade = fadeMs / 1000;
  if (fade <= 0) return 1;
  const fadeIn = (time - cue.from) / fade;
  const fadeOut = (cue.to - time) / fade;
  return Math.max(0, Math.min(1, fadeIn, fadeOut));
}

/** The proof card on screen at `time`, or null. A card with nothing to show
 *  draws nothing. */
export function cardAt(cards: ProofCard[] | undefined, time: number): ProofCard | null {
  const card = activeCue(cards, time);
  if (!card) return null;
  if (!card.text && !card.number && !card.label && !card.media) return null;
  return card;
}

export interface PushInSpec {
  minSeconds?: number;
  to?: number;
}

function easeInOutSine(t: number): number {
  return -(Math.cos(Math.PI * t) - 1) / 2;
}

/**
 * Footage scale for a slow push-in: any segment at least `minSeconds` long
 * eases 1.00 -> `to` across its length. Shorter segments, and segments whose
 * proof card shows media (a push would crop the proof), stay at 1.
 */
export function pushInScale(
  segments: Segment[] | undefined,
  time: number,
  spec: PushInSpec | undefined,
): number {
  if (!spec || !segments) return 1;
  const minSeconds = spec.minSeconds ?? 4;
  const to = spec.to ?? 1.08;
  const segment = segments.find((s) => time >= s.offset && time < s.offset + s.duration);
  if (!segment || segment.duration < minSeconds) return 1;
  if (segment.card?.media_asset_id || segment.card?.media) return 1;
  const t = Math.min(Math.max((time - segment.offset) / segment.duration, 0), 1);
  return 1 + (to - 1) * easeInOutSine(t);
}

/** A snap zoom on a key word, on the cut's clock (assemble's `punchIns`). */
export interface PunchIn {
  from: number;
  to: number;
}

/** How far a punch-in zooms, and over how many frames it snaps in and eases out. */
export const PUNCH_SCALE = 1.12;
export const PUNCH_IN_FRAMES = 4;
export const PUNCH_OUT_FRAMES = 10;

function easeOutCubic(t: number): number {
  return 1 - Math.pow(1 - t, 3);
}

/**
 * Footage scale for the edit-energy punch-in: 1.00 -> PUNCH_SCALE over
 * PUNCH_IN_FRAMES (a snap), held, then eased back to 1 over the last
 * PUNCH_OUT_FRAMES of its window. assemble decides when (key word, at most one
 * per 3 s, never over a card or mid-word) and ends each with its shot.
 */
export function punchInScale(punchIns: PunchIn[] | undefined, time: number, fps: number): number {
  const punch = activeCue(punchIns, time);
  if (!punch) return 1;
  const up = PUNCH_IN_FRAMES / fps;
  const down = PUNCH_OUT_FRAMES / fps;
  const reach = PUNCH_SCALE - 1;
  const intoSnap = (time - punch.from) / up;
  const untilEnd = (punch.to - time) / down;
  const level = Math.min(easeOutCubic(Math.min(Math.max(intoSnap, 0), 1)), easeInOutSine(Math.min(Math.max(untilEnd, 0), 1)));
  return 1 + reach * level;
}

/** The footage scale with any punch-in on top: it multiplies, so a punch
 *  during a push-in still snaps by the same amount. */
export function footageScaleWithPunch(
  base: number,
  punchIns: PunchIn[] | undefined,
  time: number,
  fps: number,
): number {
  return base * punchInScale(punchIns, time, fps);
}

export type VoiceLookName = "sans" | "serif";

export interface VoiceLook {
  family: string;
  weight: number;
  case: "as-written" | "lower";
  color: string;
}

/**
 * The two caption looks. Sans: bold grotesque, white, as written. Serif:
 * the high-contrast serif in cream, lowercase. Neither shouts.
 */
export function voiceLook(name: VoiceLookName | undefined): VoiceLook {
  if (name === "serif") {
    return {family: "instrument-serif", weight: 400, case: "lower", color: "#F4ECDC"};
  }
  return {family: "archivo", weight: 800, case: "as-written", color: "#FFFFFF"};
}

/**
 * The largest size up to `base` at which `text` fits `maxLines` lines of
 * `maxWidth`, estimated at `charWidthEm` em per character.
 */
export function fitFontSize(
  text: string,
  base: number,
  maxWidth: number,
  maxLines: number,
  charWidthEm = 0.55,
): number {
  const chars = Math.max(text.length, 1);
  const fit = (maxWidth * maxLines) / (chars * charWidthEm);
  return Math.min(base, Math.floor(fit));
}
