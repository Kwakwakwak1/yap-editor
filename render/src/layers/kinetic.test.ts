import {describe, expect, it} from "vitest";

import {withDefaults} from "../style/defaults";
import {keyFontSize, keyWordIndex, STOP_WORDS, wordState} from "./kinetic";

describe("keyWordIndex", () => {
  it("picks the longest content word, judged without punctuation", () => {
    expect(keyWordIndex(["Eight", "minutes,", "thirty-two", "seconds."])).toBe(2);
  });

  it("skips stop words and takes the earliest of equal lengths", () => {
    expect(keyWordIndex(["Fifteen", "on", "this", "sheet."])).toBe(0);
  });

  it("lets a number win over any longer word", () => {
    expect(keyWordIndex(["It", "is", "8:32"])).toBe(2);
    expect(keyWordIndex(["Absolutely", "nobody", "lost", "20", "pounds"])).toBe(3);
  });

  it("returns -1 when nothing qualifies", () => {
    expect(keyWordIndex(["a", "b"])).toBe(-1);
    expect(keyWordIndex(["that", "with", "them"])).toBe(-1);
    expect(keyWordIndex([])).toBe(-1);
  });

  it("never chooses a stop word, however long", () => {
    expect(STOP_WORDS.has("would")).toBe(true);
    expect(keyWordIndex(["would", "you"])).toBe(-1);
    expect(keyWordIndex(["There", "goes"])).toBe(1);
  });
});

describe("wordState", () => {
  it("is hidden before the word starts", () => {
    expect(wordState(0.9, 1, 140)).toEqual({opacity: 0, progress: 0});
  });

  it("enters linearly over enterMs", () => {
    const mid = wordState(1.07, 1, 140);
    expect(mid.opacity).toBeCloseTo(0.5, 5);
    expect(mid.progress).toBeCloseTo(0.5, 5);
    expect(wordState(1, 1, 140)).toEqual({opacity: 0, progress: 0});
  });

  it("is fully in after the entrance", () => {
    expect(wordState(1.141, 1, 140)).toEqual({opacity: 1, progress: 1});
    expect(wordState(5, 1, 140)).toEqual({opacity: 1, progress: 1});
  });

  it("is instant when enterMs is 0", () => {
    expect(wordState(1, 1, 0)).toEqual({opacity: 1, progress: 1});
    expect(wordState(0.999, 1, 0)).toEqual({opacity: 0, progress: 0});
  });
});

describe("withDefaults and kinetic captions", () => {
  it("keeps the kinetic block a pack sets", () => {
    const kinetic = {keyScale: 2, keyColor: "#FF4B26", wordEnterMs: 100, keyEnterMs: 300};
    const style = withDefaults({captions: {mode: "kinetic", kinetic}});
    expect(style.captions?.mode).toBe("kinetic");
    expect(style.captions?.kinetic).toEqual(kinetic);
  });
});

describe("keyFontSize", () => {
  it("keeps base * keyScale when the word fits", () => {
    expect(keyFontSize(74, 1.9, "Eight", 900)).toBeCloseTo(140.6);
  });

  it("shrinks a long word so it fits one line, but not below base", () => {
    const size = keyFontSize(74, 1.9, "brass-coloured", 900);
    expect(size).toBeLessThan(140);
    expect(size).toBeGreaterThanOrEqual(74);
    expect(size * 0.66 * "brass-coloured".length).toBeLessThanOrEqual(900 + 1e-6);
  });

  it("never goes below base, even when the box is far too narrow", () => {
    expect(keyFontSize(74, 1.9, "brass-coloured", 100)).toBe(74);
  });
});

// The same cases assemble.py's key_word_index is held to (tests/test_voiceover.py).
// A voiceover render shows only the key word and times it to when Kris says it,
// so the two must agree on which word that is.
import keyWordCases from "./key-word-cases.json";

describe("keyWordIndex shared cases", () => {
  for (const c of keyWordCases.cases) {
    it(`picks ${c.index} from ${JSON.stringify(c.words)}`, () => {
      expect(keyWordIndex(c.words)).toBe(c.index);
    });
  }
});
