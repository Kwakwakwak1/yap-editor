import {describe, expect, it} from "vitest";

import {withDefaults} from "../style/defaults";
import type {RevealSpec} from "../style/types";
import type {Segment} from "../types";
import {footageScale, revealAt, revealScaleCap} from "./reveal";

const segments: Segment[] = [
  {offset: 0, duration: 3, beat: "hook", kind: "structural"},
  {offset: 3, duration: 3, beat: "payoff", kind: "structural", reveal: true},
];

const flashZoom: RevealSpec = {
  preset: "flash-zoom",
  durationMs: 180,
  zoomFrom: 1.2,
  zoomMs: 400,
  flashOpacity: 0.8,
};

describe("revealAt", () => {
  it("is the identity with no spec, preset none, or no reveal segment", () => {
    expect(revealAt(segments, 3, undefined)).toEqual({flash: 0, scale: 1});
    expect(revealAt(segments, 3, {...flashZoom, preset: "none"})).toEqual({flash: 0, scale: 1});
    expect(revealAt(undefined, 3, flashZoom)).toEqual({flash: 0, scale: 1});
    const plain = segments.map(({reveal, ...rest}) => rest);
    expect(revealAt(plain, 3, flashZoom)).toEqual({flash: 0, scale: 1});
  });

  it("does nothing at the start of a segment not flagged reveal", () => {
    expect(revealAt(segments, 0, flashZoom)).toEqual({flash: 0, scale: 1});
  });

  it("fires at full strength at the reveal segment's offset", () => {
    const beat = revealAt(segments, 3, flashZoom);
    expect(beat.flash).toBeCloseTo(0.8, 5);
    expect(beat.scale).toBeCloseTo(1.2, 5);
  });

  it("fades the flash linearly over durationMs", () => {
    expect(revealAt(segments, 3.09, flashZoom).flash).toBeCloseTo(0.4, 5);
    expect(revealAt(segments, 3.2, flashZoom).flash).toBe(0);
  });

  it("eases the zoom back to 1 over zoomMs", () => {
    const mid = revealAt(segments, 3.2, flashZoom).scale;
    expect(mid).toBeGreaterThan(1);
    expect(mid).toBeLessThan(1.2);
    // out-cubic: past the linear midpoint by half time
    expect(mid).toBeLessThan(1.1);
    expect(revealAt(segments, 3.4, flashZoom)).toEqual({flash: 0, scale: 1});
    expect(revealAt(segments, 4.5, flashZoom)).toEqual({flash: 0, scale: 1});
  });

  it("keeps scale at 1 for preset flash", () => {
    const beat = revealAt(segments, 3, {...flashZoom, preset: "flash"});
    expect(beat.flash).toBeCloseTo(0.8, 5);
    expect(beat.scale).toBe(1);
  });

  it("keeps flash at 0 for preset zoom", () => {
    const beat = revealAt(segments, 3, {...flashZoom, preset: "zoom"});
    expect(beat.flash).toBe(0);
    expect(beat.scale).toBeCloseTo(1.2, 5);
  });

  it("uses the schema defaults when a spec names only a preset", () => {
    const beat = revealAt(segments, 3.09, {preset: "flash-zoom"});
    expect(beat.flash).toBeCloseTo(0.4, 5);
    expect(revealAt(segments, 3, {preset: "flash-zoom"}).scale).toBeCloseTo(1.2, 5);
  });
});

describe("withDefaults and reveal", () => {
  it("keeps the top-level reveal block", () => {
    expect(withDefaults({reveal: flashZoom}).reveal).toEqual(flashZoom);
  });
});

describe("revealScaleCap", () => {
  it("is zoom.maxScale when the style has a zoom block", () => {
    expect(revealScaleCap({zoom: {mode: "beat", maxScale: 1.15}} as never)).toBe(1.15);
  });

  it("is 1.2 without a zoom block", () => {
    expect(revealScaleCap({} as never)).toBe(1.2);
  });
});

describe("footageScale", () => {
  it("caps a beat at 1.2 when the style has no zoom block", () => {
    expect(footageScale(1, 1.5, {})).toBe(1.2);
  });

  it("caps a beat at zoom.maxScale when the style has a zoom block", () => {
    expect(footageScale(1, 1.2, {zoom: {maxScale: 1.15}})).toBe(1.15);
  });

  it("keeps the zoom scale when it is above the beat", () => {
    expect(footageScale(1.1, 1.05, {})).toBe(1.1);
  });

  it("falls back to the zoom scale when the beat is 1", () => {
    expect(footageScale(1.08, 1, {})).toBe(1.08);
  });
});
