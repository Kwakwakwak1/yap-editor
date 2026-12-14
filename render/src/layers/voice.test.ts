import {describe, expect, it} from "vitest";

import type {Segment} from "../types";
import {
  activeCue,
  bracketed,
  cardAt,
  fitFontSize,
  hookTitleWindow,
  keyWordOpacity,
  footageScaleWithPunch,
  punchInScale,
  pushInScale,
  voiceLook,
} from "./voice";

const seg = (offset: number, duration: number, extra: Partial<Segment> = {}): Segment => ({
  offset, duration, beat: "shot", kind: "structural", ...extra,
});

describe("hook title", () => {
  const segments = [seg(0, 1.6), seg(1.6, 1.4), seg(3.0, 2.0), seg(5.0, 4.5)];

  it("holds until the first cut at or after 3 s", () => {
    expect(hookTitleWindow(segments, 9.5, "first-beat", 3)).toEqual({from: 0, to: 3.0});
  });

  it("does not stop at an earlier cut", () => {
    const later = [seg(0, 1.6), seg(1.6, 2.0), seg(3.6, 5)];
    expect(hookTitleWindow(later, 8.6, "first-beat", 3).to).toBeCloseTo(3.6);
  });

  it("holds the whole reel when asked", () => {
    expect(hookTitleWindow(segments, 9.5, "reel", 3)).toEqual({from: 0, to: 9.5});
  });

  it("holds the whole reel when no cut comes after 3 s", () => {
    expect(hookTitleWindow([seg(0, 5)], 5, "first-beat", 3).to).toBe(5);
  });
});

describe("captions swap hard", () => {
  const cues = [
    {from: 0, to: 0.6, text: "a sheet"},
    {from: 0.6, to: 1.2, text: "of plywood"},
  ];

  it("shows the group whose window holds the moment", () => {
    expect(activeCue(cues, 0.3)?.text).toBe("a sheet");
    expect(activeCue(cues, 0.6)?.text).toBe("of plywood");
  });

  it("shows nothing outside every window", () => {
    expect(activeCue(cues, 1.2)).toBeNull();
    expect(activeCue(cues, 5)).toBeNull();
  });
});

describe("bracketed key word", () => {
  const cue = {from: 2, to: 3.1, text: "15"};

  it("is drawn in brackets", () => {
    expect(bracketed("15")).toBe("[ 15 ]");
  });

  it("fades in over 0.15 s from the spoken word", () => {
    expect(keyWordOpacity(cue, 1.99, 150)).toBe(0);
    expect(keyWordOpacity(cue, 2.0, 150)).toBe(0);
    expect(keyWordOpacity(cue, 2.075, 150)).toBeCloseTo(0.5);
    expect(keyWordOpacity(cue, 2.15, 150)).toBeCloseTo(1);
  });

  it("holds, then fades out by its end", () => {
    expect(keyWordOpacity(cue, 2.9, 150)).toBe(1);
    expect(keyWordOpacity(cue, 3.025, 150)).toBeCloseTo(0.5);
    expect(keyWordOpacity(cue, 3.1, 150)).toBe(0);
  });
});

describe("proof cards", () => {
  const cards = [{from: 2.3, to: 4.6, number: "15", label: "per sheet"}];

  it("shows a card inside its window", () => {
    expect(cardAt(cards, 3)?.number).toBe("15");
  });

  it("shows nothing when there is no card", () => {
    expect(cardAt([], 3)).toBeNull();
    expect(cardAt(undefined, 3)).toBeNull();
    expect(cardAt(cards, 2.29)).toBeNull();
    expect(cardAt(cards, 4.6)).toBeNull();
  });

  it("draws nothing for a card with nothing to show", () => {
    expect(cardAt([{from: 0, to: 5}], 1)).toBeNull();
  });
});

describe("slow push-in", () => {
  const spec = {minSeconds: 4, to: 1.08};

  it("pushes a long shot from 1.00 to 1.08 across it", () => {
    const segments = [seg(0, 2), seg(2, 5)];
    expect(pushInScale(segments, 2, spec)).toBe(1);
    expect(pushInScale(segments, 4.5, spec)).toBeCloseTo(1.04);
    expect(pushInScale(segments, 6.99, spec)).toBeCloseTo(1.08, 2);
  });

  it("is eased, slow at both ends", () => {
    const segments = [seg(0, 8)];
    const early = pushInScale(segments, 0.8, spec) - 1;
    expect(early).toBeLessThan(0.08 * 0.1);
  });

  it("leaves a short shot alone", () => {
    expect(pushInScale([seg(0, 3.99)], 2, spec)).toBe(1);
  });

  it("never pushes a shot carrying card media", () => {
    const segments = [seg(0, 6, {card: {media_asset_id: "m1"}})];
    expect(pushInScale(segments, 3, spec)).toBe(1);
  });

  it("still pushes a shot whose card is text only", () => {
    const segments = [seg(0, 6, {card: {number: "15"}})];
    expect(pushInScale(segments, 3, spec)).toBeGreaterThan(1);
  });

  it("is off without a spec", () => {
    expect(pushInScale([seg(0, 6)], 3, undefined)).toBe(1);
  });
});

describe("caption looks", () => {
  it("sans is a bold white grotesque, as written", () => {
    const look = voiceLook("sans");
    expect(look).toMatchObject({family: "archivo", case: "as-written", color: "#FFFFFF"});
    expect(look.weight).toBeGreaterThanOrEqual(700);
  });

  it("serif is lowercase cream in the high-contrast serif", () => {
    expect(voiceLook("serif")).toMatchObject({family: "instrument-serif", case: "lower", weight: 400});
    expect(voiceLook("serif").color).not.toBe("#FFFFFF");
  });

  it("never shouts", () => {
    expect(voiceLook("sans").case).not.toBe("upper");
    expect(voiceLook("serif").case).not.toBe("upper");
    expect(voiceLook(undefined).family).toBe("archivo");
  });
});

describe("fitting text", () => {
  it("keeps the base size when the text fits", () => {
    expect(fitFontSize("short", 90, 860, 2)).toBe(90);
  });

  it("shrinks a long line to fit within its lines", () => {
    const text = "Fifteen ornaments from one sheet of plywood, printed and finished";
    const size = fitFontSize(text, 90, 860, 2);
    expect(size).toBeLessThan(90);
    expect(text.length * size * 0.55).toBeLessThanOrEqual(860 * 2 + 1);
  });
});

describe("punch-in on the key word", () => {
  const fps = 30;
  const punch = [{from: 2.0, to: 3.0}];

  it("is at rest outside its window", () => {
    expect(punchInScale(punch, 1.99, fps)).toBe(1);
    expect(punchInScale(punch, 3.0, fps)).toBe(1);
    expect(punchInScale(undefined, 2.5, fps)).toBe(1);
  });

  it("snaps to 1.12 within four frames", () => {
    expect(punchInScale(punch, 2.0, fps)).toBe(1);
    expect(punchInScale(punch, 2.0 + 2 / fps, fps)).toBeGreaterThan(1.06);
    expect(punchInScale(punch, 2.0 + 4 / fps, fps)).toBeCloseTo(1.12, 6);
  });

  it("holds, then eases back over the last ten frames", () => {
    expect(punchInScale(punch, 2.5, fps)).toBeCloseTo(1.12, 6);
    expect(punchInScale(punch, 3.0 - 10 / fps, fps)).toBeCloseTo(1.12, 6);
    const mid = punchInScale(punch, 3.0 - 5 / fps, fps);
    expect(mid).toBeGreaterThan(1.03);
    expect(mid).toBeLessThan(1.09);
    expect(punchInScale(punch, 3.0 - 0.5 / fps, fps)).toBeLessThan(1.01);
  });

  it("rides on the push-in rather than replacing it", () => {
    expect(footageScaleWithPunch(1.05, punch, 2.5, fps)).toBeCloseTo(1.05 * 1.12, 6);
    expect(footageScaleWithPunch(1.05, punch, 1.0, fps)).toBeCloseTo(1.05, 6);
  });
});
