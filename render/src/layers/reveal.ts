import type {RevealSpec} from "../style/types";
import type {Segment} from "../types";

/**
 * The reveal beat at a moment: a white flash and a zoom punch that fire at the
 * start of every segment the cut plan flagged `reveal`.
 *
 * Returns the identity -- no flash, scale 1 -- whenever nothing is firing, so a
 * style without a reveal block renders exactly as it did before.
 */

const IDENTITY = {flash: 0, scale: 1};

function easeOutCubic(t: number): number {
  return 1 - Math.pow(1 - t, 3);
}

/**
 * The most a reveal punch may scale the footage. The staged frame is sized for
 * zoom.maxScale, so a reveal past it would upscale beyond what the existing zoom
 * path allows; without a zoom block there is no staging headroom beyond 1.2.
 */
export function revealScaleCap(style: unknown): number {
  const zoom = (style as {zoom?: {maxScale?: number}} | undefined)?.zoom;
  if (!zoom) return 1.2;
  return Math.max(zoom.maxScale ?? 1.2, 1);
}

/**
 * The footage scale for a frame: the zoom path's scale, or the beat's scale
 * clamped to revealScaleCap, whichever is larger. The clamp is what keeps a beat
 * from upscaling past the staged frame, so it lives here where a test can pin it.
 */
export function footageScale(zoomScale: number, beatScale: number, style: unknown): number {
  return Math.max(zoomScale, Math.min(beatScale, revealScaleCap(style)));
}

export function revealAt(
  segments: Segment[] | undefined,
  time: number,
  spec?: RevealSpec,
): {flash: number; scale: number} {
  const preset = spec?.preset ?? "none";
  if (!spec || preset === "none" || !segments) return IDENTITY;

  const durationMs = spec.durationMs ?? 180;
  const zoomMs = spec.zoomMs ?? 400;
  const zoomFrom = spec.zoomFrom ?? 1.2;
  const flashOpacity = spec.flashOpacity ?? 0.8;
  const windowSeconds = Math.max(durationMs, zoomMs) / 1000;

  const segment = segments.find(
    (s) => s.reveal === true && s.offset <= time && time < s.offset + windowSeconds,
  );
  if (!segment) return IDENTITY;

  const elapsedMs = (time - segment.offset) * 1000;

  let flash = 0;
  if ((preset === "flash" || preset === "flash-zoom") && elapsedMs < durationMs) {
    flash = flashOpacity * (1 - elapsedMs / durationMs);
  }

  let scale = 1;
  if ((preset === "zoom" || preset === "flash-zoom") && elapsedMs < zoomMs) {
    scale = zoomFrom + (1 - zoomFrom) * easeOutCubic(elapsedMs / zoomMs);
  }

  return {flash, scale};
}
