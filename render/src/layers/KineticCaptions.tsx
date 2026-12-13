import React from "react";
import {spring, useCurrentFrame, useVideoConfig} from "remotion";

import {
  applyCase,
  captionAnchorStyle,
  captionLineBoxStyle,
  captionWordStyle,
  type CSSProperties,
} from "../style/css";
import type {CaptionStyle} from "../style/types";
import type {Caption} from "../types";
import {keyFontSize, keyWordIndex, wordState, wordsFor} from "./kinetic";

/**
 * Kinetic captions: each word of the active cue appears as it is spoken and
 * stays until the cue ends, and the key word -- a number, else the longest
 * content word -- sits on its own line in the accent at `keyScale`, popping
 * in on a spring when it is said.
 *
 * Every word's look still comes from ../style/css, so the shadow, family and
 * tracking match the other caption modes; this layer only adds the entrance
 * and the key word's colour and size. Kris's rule is shadowed text with no
 * plate, which is what a style with `box.enabled: false` renders here.
 */
export const KineticCaptions: React.FC<{captions: Caption[]; style: CaptionStyle}> = ({
  captions,
  style,
}) => {
  const frame = useCurrentFrame();
  const {fps, width} = useVideoConfig();
  const time = frame / fps;

  const active = captions.find((cue) => time >= cue.from && time <= cue.to);
  if (!active) return null;

  const kinetic = style.kinetic ?? {};
  const keyScale = kinetic.keyScale ?? 1.9;
  const keyColor = kinetic.keyColor ?? style.colors?.active;
  const wordEnterMs = kinetic.wordEnterMs ?? 140;
  const keyEnterMs = kinetic.keyEnterMs ?? 260;

  // Only the fields a style actually set: Remotion spreads this over its own
  // defaults, so an explicit `undefined` would wipe a default out.
  const springConfig = Object.fromEntries(
    Object.entries(style.animation?.spring ?? {}).filter(([, v]) => v !== undefined),
  );

  const words = wordsFor(active);
  const keyIndex = keyWordIndex(words.map((w) => w.word));
  const lineBox = captionLineBoxStyle(style);
  const size = style.size?.portrait ?? 58;
  const maxKeyWidth = width - 2 * (style.anchor?.insetX ?? 54);

  // Non-key words are grouped into runs so the key word can break the line
  // as a block of its own, with the words before and after it on either side.
  const runs: React.ReactNode[][] = [[]];
  const blocks: React.ReactNode[] = [];
  const flushRun = (key: string) => {
    const run = runs[runs.length - 1];
    if (run.length === 0) return;
    blocks.push(
      lineBox ? (
        <span key={key} style={lineBox}>
          {run}
        </span>
      ) : (
        <React.Fragment key={key}>{run}</React.Fragment>
      ),
    );
    runs.push([]);
  };

  words.forEach(({word, start}, index) => {
    const text = applyCase(word, style.case, index === 0);
    const base = captionWordStyle(style, {
      isActive: false,
      isLast: index === words.length - 1,
    });

    if (index === keyIndex) {
      const enter = wordState(time, start, keyEnterMs);
      const pop = spring({
        frame: frame - start * fps,
        fps,
        config: springConfig,
      });
      const keySize = keyFontSize(size, keyScale, text, maxKeyWidth);
      const keyStyle: CSSProperties = {
        ...base,
        display: "block",
        marginRight: 0,
        color: keyColor,
        whiteSpace: "nowrap",
        fontSize: keySize,
        letterSpacing: `${(style.tracking ?? 0) * keySize}px`,
        opacity: enter.opacity,
        // 0.6 -> 1, overshoot allowed: the pop is the point of the key word.
        transform: `scale(${0.6 + 0.4 * pop})`,
      };
      flushRun(`run-${index}`);
      blocks.push(
        <span key={`${start}-${index}`} style={keyStyle}>
          {text}
        </span>,
      );
      return;
    }

    const enter = wordState(time, start, wordEnterMs);
    runs[runs.length - 1].push(
      <span
        key={`${start}-${index}`}
        style={{
          ...base,
          opacity: enter.opacity,
          transform: `translateY(${12 * (1 - enter.progress)}px)`,
        }}
      >
        {text}
      </span>,
    );
  });
  flushRun("run-end");

  return <div style={captionAnchorStyle(style)}>{blocks}</div>;
};
