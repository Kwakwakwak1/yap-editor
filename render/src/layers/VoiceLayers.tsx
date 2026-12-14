import React from "react";
import {Img, staticFile, useCurrentFrame, useVideoConfig} from "remotion";

import {applyCase, resolveFontStack, type CSSProperties} from "../style/css";
import type {CaptionStyle, HookTitleSpec, KeyWordSpec, ProofCardsSpec} from "../style/types";
import type {Caption, Segment} from "../types";
import {
  activeCue,
  bracketed,
  cardAt,
  fitFontSize,
  hookTitleWindow,
  keyWordOpacity,
  voiceLook,
  type ProofCard,
  type TimedText,
} from "./voice";

/**
 * The "Voice and proof" layers. Plateless, shadowed text throughout (Kris's
 * rule); every timing decision is in ./voice and assemble.py.
 */

const DEFAULT_SHADOW = "0 2px 18px rgba(0,0,0,0.55), 0 1px 4px rgba(0,0,0,0.65)";

function textShadow(style: CaptionStyle): string {
  const shadows = Array.isArray(style.shadow) ? style.shadow : style.shadow ? [style.shadow] : [];
  const parts = shadows
    .filter((s) => (s.blur ?? 0) > 0 || (s.y ?? 0) !== 0)
    .map((s) => `0 ${s.y ?? 0}px ${s.blur ?? 0}px ${s.color}`);
  return parts.join(", ") || DEFAULT_SHADOW;
}

function centred(centerY: number, height: number, width: number, inset: number): CSSProperties {
  return {
    position: "absolute",
    left: inset,
    width: width - 2 * inset,
    top: Math.round(centerY * height),
    transform: "translateY(-50%)",
    textAlign: "center",
  };
}

/** 1-3 word groups of what he said, hard swap, lower-middle of the frame. */
export const VoiceCaptions: React.FC<{captions: Caption[]; style: CaptionStyle}> = ({
  captions,
  style,
}) => {
  const frame = useCurrentFrame();
  const {fps, width, height} = useVideoConfig();
  const cue = activeCue(captions, frame / fps);
  if (!cue) return null;
  const look = voiceLook(style.voice?.look);
  const size = style.size?.portrait ?? 84;
  return (
    <div style={centred(style.voice?.centerY ?? 0.55, height, width, style.anchor?.insetX ?? 54)}>
      <span
        style={{
          fontFamily: resolveFontStack(look.family),
          fontWeight: look.weight,
          fontSize: size,
          lineHeight: style.lineHeight ?? 1.1,
          color: look.color,
          textShadow: textShadow(style),
        }}
      >
        {applyCase(cue.text, look.case, true)}
      </span>
    </div>
  );
};

/** One key word per line, bracketed, centred-upper, on his word. */
export const KeyWord: React.FC<{
  keyWords: TimedText[] | undefined;
  spec: KeyWordSpec | undefined;
  captions: CaptionStyle;
}> = ({keyWords, spec, captions}) => {
  const frame = useCurrentFrame();
  const {fps, width, height} = useVideoConfig();
  if (!spec || spec.enabled === false) return null;
  const time = frame / fps;
  const cue = activeCue(keyWords, time);
  if (!cue) return null;
  const look = voiceLook(captions.voice?.look);
  const text = bracketed(applyCase(cue.text, look.case, true));
  const inset = 54;
  const size = fitFontSize(text, spec.size ?? 132, width - 2 * inset, 1, 0.6);
  return (
    <div style={centred(spec.centerY ?? 0.4, height, width, inset)}>
      <span
        style={{
          fontFamily: resolveFontStack(look.family),
          fontWeight: look.weight,
          fontSize: size,
          lineHeight: 1,
          whiteSpace: "nowrap",
          color: spec.color ?? look.color,
          textShadow: textShadow(captions),
          opacity: keyWordOpacity(cue, time, spec.fadeMs ?? 150),
        }}
      >
        {text}
      </span>
    </div>
  );
};

/** The hook line, top third, from frame 0 to the first cut after 3 s. */
export const HookTitle: React.FC<{
  text: string | undefined;
  spec: HookTitleSpec | undefined;
  segments: Segment[] | undefined;
  total: number;
  captions: CaptionStyle;
  scheduled?: {from: number; to: number};
}> = ({text, spec, segments, total, captions, scheduled}) => {
  const frame = useCurrentFrame();
  const {fps, width} = useVideoConfig();
  if (!spec || spec.enabled === false || !text?.trim()) return null;
  const window = scheduled ?? hookTitleWindow(segments, total, spec.hold, spec.minSeconds ?? 3);
  const time = frame / fps;
  if (time < window.from || time >= window.to) return null;
  const maxWidth = Math.round(width * (spec.widthPct ?? 0.8));
  const maxLines = spec.maxLines ?? 2;
  const size = fitFontSize(text, spec.size ?? 88, maxWidth, maxLines);
  const lineHeight = 1.08;
  return (
    <div
      style={{
        position: "absolute",
        top: spec.top ?? 220,
        left: Math.round((width - maxWidth) / 2),
        width: maxWidth,
        textAlign: "center",
        fontFamily: resolveFontStack(spec.family ?? "archivo"),
        fontWeight: spec.weight ?? 800,
        fontSize: size,
        lineHeight,
        letterSpacing: `${-0.01 * size}px`,
        color: spec.color ?? "#FFFFFF",
        textShadow: textShadow(captions),
        maxHeight: Math.ceil(size * lineHeight * maxLines),
        overflow: "hidden",
      }}
    >
      {text}
    </div>
  );
};

/** A rounded inset card, hard cut in and out, top-left. */
export const ProofCards: React.FC<{cards: ProofCard[] | undefined; spec: ProofCardsSpec | undefined}> = ({
  cards,
  spec,
}) => {
  const frame = useCurrentFrame();
  const {fps, width} = useVideoConfig();
  if (!spec || spec.enabled === false) return null;
  const card = cardAt(cards, frame / fps);
  if (!card) return null;
  const cardWidth = Math.round(width * (spec.widthPct ?? 0.4));
  const [x, y] = spec.inset ?? [54, 440];
  const family = resolveFontStack(spec.family ?? "archivo");
  const ink = spec.ink ?? "#111111";
  return (
    <div
      style={{
        position: "absolute",
        left: x,
        top: y,
        width: cardWidth,
        borderRadius: spec.radius ?? 24,
        overflow: "hidden",
        backgroundColor: spec.background ?? "#FFFFFF",
        boxShadow: "0 10px 32px rgba(0,0,0,0.32)",
        padding: card.media ? 0 : "28px 30px",
        boxSizing: "border-box",
        fontFamily: family,
        color: ink,
      }}
    >
      {card.media ? (
        <Img src={staticFile(card.media)} style={{width: "100%", display: "block"}} />
      ) : null}
      {card.number ? (
        <div
          style={{
            fontSize: fitFontSize(card.number, 128, cardWidth - 60, 1, 0.62),
            fontWeight: 800,
            lineHeight: 1,
            color: spec.accent ?? ink,
            letterSpacing: "-0.02em",
          }}
        >
          {card.number}
        </div>
      ) : null}
      {card.label ? (
        <div style={{fontSize: 40, fontWeight: 600, lineHeight: 1.15, marginTop: card.number ? 10 : 0}}>
          {card.label}
        </div>
      ) : null}
      {card.text ? (
        <div style={{fontSize: 44, fontWeight: 700, lineHeight: 1.15, marginTop: card.number || card.label ? 12 : 0}}>
          {card.text}
        </div>
      ) : null}
    </div>
  );
};
