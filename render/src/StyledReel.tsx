import React from "react";
import {AbsoluteFill, Audio, staticFile, useCurrentFrame, useVideoConfig} from "remotion";

// Imported for its side effect: the registry injects every bundled @font-face
// at module load, and nothing else references it now that ./style/css owns the
// family names. Dropping this import does not fail a build or a render -- it
// silently renders every style in a system fallback, which is exactly how it
// went unnoticed once before.
import "./fonts/registry";

import {Captions} from "./layers/Captions";
import {Endcard} from "./layers/Endcard";
import {Footage} from "./layers/Footage";
import {Headline} from "./layers/Headline";
import {LogoBug} from "./layers/LogoBug";
import {LowerThird} from "./layers/LowerThird";
import {Scrim} from "./layers/Scrim";
import {StepLabels} from "./layers/StepLabels";
import {HookTitle, KeyWord, ProofCards} from "./layers/VoiceLayers";
import {footageScaleWithPunch, pushInScale} from "./layers/voice";
import {footageScale, revealAt} from "./layers/reveal";
import {originFor, scaleAt} from "./layers/zoom";
import {transitionAt, transitionStyle} from "./transitions/presets";
import {withDefaults} from "./style/defaults";
import {endcardSeconds} from "./style/duration";
import type {StyledReelProps} from "./types";

/**
 * One composition, driven by a resolved style spec.
 *
 * This replaces the two hardcoded compositions. Ten styles cannot mean ten more
 * .tsx files, and the composition was never the right axis anyway: PortraitFull
 * and LandscapeOnBlack both render 1080x1920 and differ only in how the source
 * sits inside that frame. What looked like two templates was one template and
 * two fits.
 *
 * The spec arrives already resolved -- every @token replaced with the brand's
 * real accent, a bundled font key, an asset URL -- so nothing here knows what a
 * brand is. `withDefaults` fills any field a older pack version omitted, so the
 * layers can read `style.captions.size.portrait` without guarding each access.
 *
 * Grade is deliberately NOT here: it belongs in ffmpeg, in assemble's existing
 * re-encode, rather than as a per-frame CSS filter in headless Chrome -- and
 * putting it there means the preview shows it too.
 *
 * Still to come: music and b-roll.
 */
export const StyledReel: React.FC<StyledReelProps> = (props) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const style = withDefaults(props.style);
  const width = style.render?.width ?? 1080;
  const height = style.render?.height ?? 1920;
  const canvas = style.render?.canvas ?? "portrait";
  const fit = props.sourceOrientation
    ? style.sourceFit?.[props.sourceOrientation]
    : style.sourceFit?.[canvas];

  const furniture = style.furniture ?? {};
  // The reveal beat rides on top of the zoom rather than replacing it: the
  // larger of the two scales wins, so a reveal inside a punch never shrinks.
  const beat = revealAt(props.segments, frame / fps, style.reveal);

  return (
    <AbsoluteFill style={{backgroundColor: "#000000"}}>
      {/* Punctuation is applied to the FOOTAGE, not the whole frame: a whip
          that dragged the captions with it would make the text unreadable at
          exactly the moment it is being read. */}
      <Footage
        clip={props.clip}
        muted={Boolean(props.audio)}
        width={width}
        height={height}
        fit={fit}
        scale={footageScaleWithPunch(
          Math.max(
            footageScale(scaleAt(style, props.segments, frame / fps), beat.scale, style),
            pushInScale(props.segments, frame / fps, style.pushIn),
          ),
          props.punchIns,
          frame / fps,
          fps,
        )}
        origin={originFor(style)}
        transition={transitionStyle(
          transitionAt(style.transitions, props.segments, frame / fps),
        )}
      />
      {props.audio ? <Audio src={staticFile(props.audio)} /> : null}

      {/* The reveal flash covers the footage only: above it, below the scrims
          and every piece of text, so the line being revealed stays readable. */}
      {beat.flash > 0 ? (
        <AbsoluteFill style={{backgroundColor: "#FFFFFF", opacity: beat.flash}} />
      ) : null}

      {/* Scrims sit above the footage and below every piece of text, which is
          the only ordering that makes them do their job. */}
      <Scrim edge="top" spec={style.scrim?.top} width={width} />
      <Scrim edge="bottom" spec={style.scrim?.bottom} width={width} />

      <Headline text={props.headline} spec={furniture.headline} width={width} />
      <StepLabels spec={furniture.stepLabels} segments={props.segments} />
      <LowerThird spec={furniture.lowerThird} />
      {/* Voice and proof: the card sits under the text, the hook title and
          bracketed key word above the footage. Each draws nothing unless its
          style block is present and something is timed for this frame. */}
      <ProofCards cards={props.cards} spec={style.proofCards} />
      <HookTitle
        text={props.hook}
        spec={style.hookTitle}
        segments={props.segments}
        total={props.durationInSeconds ?? 0}
        captions={style.captions ?? {}}
        scheduled={props.hookWindow}
      />
      <KeyWord keyWords={props.keyWords} spec={style.keyWord} captions={style.captions ?? {}} />
      <Captions captions={props.captions} style={style.captions ?? {}} />
      <LogoBug spec={furniture.logoBug} />

      {/* Last, and full-bleed: the endcard covers everything, including the
          logo bug that is otherwise on screen for the whole reel. */}
      <Endcard
        spec={furniture.endcard}
        cutSeconds={props.durationInSeconds ?? 0}
      />
    </AbsoluteFill>
  );
};
