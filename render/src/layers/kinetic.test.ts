import {describe, expect, it} from "vitest";

import {withDefaults} from "../style/defaults";
import {keyWordIndex, STOP_WORDS, wordState} from "./kinetic";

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
