#!/usr/bin/env python3
"""Execute a hand-edited cuts.json using deterministic FFmpeg passes."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from common import (
    REPO_ROOT,
    display_path,
    ffprobe_json,
    has_audio,
    load_json,
    map_words_to_timeline,
    measure_loudness,
    normalize_word,
    project_rows_to_timeline,
    media_duration,
    repo_path,
    safe_record_path,
    run_command,
    video_pixel_format,
    write_json,
)
from grade import filter_string
from edit_energy import energy_enabled, measure_motion, plan_energy, punch_ins, ramp_filter
from align import align
from script_spelling import correct_cues, plausible_respelling, respell


ENCODERS = {"libx264", "h264_videotoolbox", "h264_nvenc"}


def number(value: Any, field: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a number") from exc


def validate_plan(plan: Dict[str, Any]) -> Tuple[str, int, Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    # 2 adds the `style` block. 1 is still accepted: a plan written before style
    # packs must keep assembling, and it simply stages props without a style,
    # which the renderer treats as "use the defaults".
    if plan.get("version") not in (1, 2):
        raise ValueError("version must be 1 or 2")
    slug = plan.get("slug")
    if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9-]+", slug):
        raise ValueError("slug must match [a-z0-9-]+")
    fps = int(plan.get("fps", 30))
    if fps <= 0:
        raise ValueError("fps must be positive")
    takes = plan.get("takes")
    if not isinstance(takes, dict) or not takes:
        raise ValueError("takes must be a non-empty object")
    normalized_takes: Dict[str, Dict[str, Any]] = {}
    for take_id, take in takes.items():
        if not isinstance(take, dict) or not isinstance(take.get("path"), str):
            raise ValueError(f"take {take_id!r} is missing path")
        path = repo_path(take["path"])
        if not path.exists():
            raise ValueError(f"take path does not exist for {take_id}: {take['path']}")
        normalized_takes[str(take_id)] = dict(take, _path=path)
    segments = plan.get("segments")
    if not isinstance(segments, list) or not segments:
        raise ValueError("segments must be a non-empty array")
    for index, segment in enumerate(segments):
        if not isinstance(segment, dict):
            raise ValueError(f"segment {index} is not an object")
        take_id = segment.get("take")
        if take_id not in normalized_takes:
            raise ValueError(f"segment {index} names unknown take {take_id!r}")
        start = number(segment.get("start"), f"segment {index} start")
        end = number(segment.get("end"), f"segment {index} end")
        if start >= end:
            raise ValueError(f"segment {index} must have start < end")
        if segment.get("kind", "mechanical") == "structural" and not str(segment.get("reason", "")).strip():
            raise ValueError(f"segment {index} is structural but has no reason")
    return slug, fps, normalized_takes, segments


def encoder_args(encoder: str) -> List[str]:
    if encoder == "libx264":
        return ["-preset", "veryfast", "-crf", "18"]
    if encoder == "h264_videotoolbox":
        return ["-b:v", "8M"]
    return ["-preset", "p4", "-cq", "19"]


def caption_words(path: Path) -> List[Dict[str, Any]]:
    try:
        data = load_json(path)
    except (OSError, ValueError):
        return []
    return data.get("words", []) if isinstance(data, dict) else []


def apply_corrections(
    words: Sequence[Dict[str, Any]],
    corrections: Sequence[Dict[str, Any]],
    take_id: str,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Respell words a person corrected, and refuse the ones that no longer fit.

    Applied here, at load, rather than to the finished cues -- this is the last
    point where a word still knows which take and index it came from.
    map_words_to_timeline returns `{from, to, text}` and drops everything else,
    by design, so a correction pinned to a word cannot be matched after it.

    THE `from` CHECK IS THE SAFETY MECHANISM. Re-transcribing a take shifts
    every index after an inserted word. A correction applied blindly would then
    respell whatever moved into that slot -- on screen, in someone's voice, with
    nothing downstream able to tell. So a correction whose original text no
    longer matches is refused and reported, never applied.

    Matching ignores case and surrounding punctuation: whisper writes
    "Quackwackwack," and a person types the word. Refusing that would be a
    refusal for something that is not a difference.
    """
    out = [dict(word) for word in words]
    refused: List[str] = []
    for correction in corrections:
        if str(correction.get("take", "")) != str(take_id):
            continue
        index = int(correction.get("word_index", -1))
        was = str(correction.get("from", ""))
        now = str(correction.get("to", ""))
        if index < 0 or index >= len(out):
            refused.append(
                f"take {take_id} word {index} ({was!r} -> {now!r}): the "
                f"transcript has only {len(out)} words")
            continue
        found = str(out[index].get("word", ""))
        if normalize_word(found) != normalize_word(was):
            refused.append(
                f"take {take_id} word {index}: expected {was!r} but the "
                f"transcript now says {found!r} - the correction was not applied")
            continue
        # The same threshold the script pass is held to, and for the same
        # reason: a caption containing a word nobody said is a lie the viewer
        # has no way to detect. A person typing one is still typing one.
        #
        # `override` is how they say "I did say this" -- for a word whisper
        # mangled beyond a respelling, which script_spelling deliberately
        # cannot fix ("kwak" for "quack" is 0.222, below pairs that must be
        # refused). Explicit rather than implied, because it is the only path
        # that can put an unheard word on screen.
        if not correction.get("override") and not plausible_respelling(
                normalize_word(found), normalize_word(now)):
            refused.append(
                f"take {take_id} word {index}: {now!r} is not a respelling of "
                f"{found!r} - set override on the correction to apply it anyway")
            continue
        # respell() keeps the transcript's punctuation, which is the same split
        # the script pass makes: a comma is not part of what somebody corrected,
        # and dropping it would change the caption's grouping.
        out[index] = dict(out[index], word=respell(found, now), manual=True)
    return out, refused


def sentence_end(word: str) -> bool:
    return bool(re.search(r"[.!?][\"')\]]*$", word))


def caption_grouping(plan: Dict[str, Any], cli_words: int, cli_seconds: float) -> Tuple[int, float]:
    """How many words a cue holds, and for how long.

    The style decides this when it has an opinion: 3 words at 1.2s reads nothing
    like 7 at 3.0s, and that difference is as much a part of a style as its
    typeface. It was a CLI flag, which meant every style got whatever the worker
    happened to pass.

    The CLI values remain the default, so a plan with no style -- or a style
    that declines to say -- assembles exactly as it always did.
    """
    grouping = (((plan.get("style") or {}).get("captions") or {}).get("grouping") or {})
    words = grouping.get("maxWords")
    seconds = grouping.get("maxSeconds")
    return (
        int(words) if isinstance(words, (int, float)) and words > 0 else cli_words,
        float(seconds) if isinstance(seconds, (int, float)) and seconds > 0 else cli_seconds,
    )


def props_fingerprint(props: Dict[str, Any]) -> str:
    """A sha256 over everything in props except the fingerprint itself.

    The worker reads props back after staging and checks this. That read-back is
    inherited from `patch_accent`, which existed because assemble never wrote
    the accent and the worker had to patch it in afterwards -- but the check it
    performed guarded a real and separate failure: the MiniKWork sparse image
    can re-attach read-only, leaving an intact, stale, and entirely renderable
    props.json on disk. A render from that file succeeds and publishes the wrong
    look, which is the worst kind of failure because nothing reports it.

    Patching is gone now that the style is written at source. The witness is
    not, and it covers every field rather than one colour.
    """
    payload = {k: v for k, v in props.items() if k != "specHash"}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def render_segments(resolved_segments: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The per-segment timeline the renderer needs, and nothing more.

    `offset` and `duration` place each segment on the cut's timeline. `beat` and
    `kind` are what a style keys off: a transition can punctuate *structural*
    joins — where the edit made an editorial decision — while leaving
    *mechanical* joins invisible, and a beat name can drive an on-screen label.
    Both already exist in cuts.json, so this costs nothing to carry.

    The editorial `reason` is deliberately excluded. It exists for the human at
    the approval gate, it is long free text, and the renderer has no use for it.
    """
    out: List[Dict[str, Any]] = []
    for segment in resolved_segments:
        item: Dict[str, Any] = {
            "offset": round(float(segment.get("offset", 0.0)), 3),
            "duration": round(float(segment.get("duration", 0.0)), 3),
            "beat": str(segment.get("beat", "")),
            # Matches the default used when this is printed for the operator, so
            # a segment without an explicit kind reads the same in both places.
            "kind": str(segment.get("kind", "mechanical")),
        }
        # Only when set: absent keeps props byte-identical for existing cuts.
        if segment.get("reveal"):
            item["reveal"] = True
        card = proof_card(segment.get("card"))
        if card:
            item["card"] = card
        out.append(item)
    return out


#: The fields a proof card may carry; anything else is dropped.
CARD_FIELDS = ("text", "number", "label", "media_asset_id")


def proof_card(value: Any) -> Optional[Dict[str, str]]:
    """A segment's `card`, reduced to its known, non-blank string fields, or
    None when nothing drawable is left -- no card means nothing is drawn."""
    if not isinstance(value, dict):
        return None
    card = {key: str(value[key]).strip() for key in CARD_FIELDS
            if isinstance(value.get(key), (str, int, float)) and str(value[key]).strip()}
    return card or None


def line_words(
    text: str, offset: float, duration: float, step: float = 0.22, lead: float = 0.1,
) -> List[Dict[str, Any]]:
    """Word timings for a line typed on screen over one segment.

    Words land `step` apart after `lead`; if they would not fit before the
    segment's end (minus 0.05) the step shrinks so they do.
    """
    tokens = text.split()
    if not tokens:
        return []
    count = len(tokens)
    end = offset + duration - 0.05
    if lead + count * step > duration - 0.05:
        # A very short segment can leave no room at all; keep a floor so word
        # times still increase and none lands before offset + lead.
        step = max((duration - 0.05 - lead) / count, 0.01)
    starts = [offset + lead + index * step for index in range(count)]
    words: List[Dict[str, Any]] = []
    for index, token in enumerate(tokens):
        start = starts[index]
        stop = starts[index + 1] if index + 1 < count else max(end, start + 0.05)
        words.append({"from": round(start, 3), "to": round(stop, 3), "text": token})
    return words


def size_from_probe(probe: Dict[str, Any]) -> Tuple[int, int]:
    """Display (width, height) of the first video stream, rotation applied."""
    for stream in probe.get("streams", []):
        if stream.get("codec_type") != "video":
            continue
        width, height = int(stream["width"]), int(stream["height"])
        rotation = 0
        for side_data in stream.get("side_data_list", []) or []:
            if "rotation" in side_data:
                rotation = int(side_data["rotation"])
                break
        if abs(rotation) % 180 == 90:
            width, height = height, width
        return width, height
    raise ValueError("probe contains no video stream")


def display_size(path: Path) -> Tuple[int, int]:
    return size_from_probe(ffprobe_json(
        path, "stream=codec_type,width,height:stream_side_data=rotation"))


def segment_scale_filter(width: int, target: Optional[Tuple[int, int]]) -> str:
    if target is None:
        return f"scale={width}:-2"
    w, h = target
    return f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"


def normalised_target(
    width: int, sizes: Dict[str, Tuple[int, int]], first_take: str,
) -> Optional[Tuple[int, int]]:
    """Common frame for a cut whose takes differ in aspect ratio, else None.

    Orientation alone is not enough: two portrait clips of different ratios get
    different heights from `scale=W:-2` and break the `-c copy` concat.
    """
    w0, h0 = sizes[first_take]
    r0 = w0 / h0
    if all(abs(w / h - r0) / r0 <= 0.01 for w, h in sizes.values()):
        return None
    return width, int(round(width * h0 / w0 / 2) * 2)


def takes_in_use(
    sizes: Dict[str, Tuple[int, int]], segments: Sequence[Dict[str, Any]],
) -> Dict[str, Tuple[int, int]]:
    """Sizes of the takes some segment references -- the ones orientation is judged on."""
    used = {str(seg["take"]) for seg in segments}
    return {take: size for take, size in sizes.items() if take in used}


def caption_cue(words: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Build one cue, carrying the real per-word timings alongside the joined text.

    The word times are measured -- transcribe.py always runs with
    `word_timestamps=True` -- but this function used to emit only `text`, so the
    renderer re-derived them by weighting each word's character length across the
    cue span. Every word-level caption effect was therefore an approximation of
    data we already had. `words` is additive: `from`, `to` and `text` are
    unchanged, so captions.srt and any existing consumer are unaffected.
    """
    return {
        "from": round(words[0]["from"], 3),
        "to": round(words[-1]["to"], 3),
        "text": " ".join(item["text"] for item in words),
        "words": [
            {
                "from": round(item["from"], 3),
                "to": round(item["to"], 3),
                "text": item["text"],
            }
            for item in words
        ],
    }


def format_srt_time(seconds: float) -> str:
    milliseconds = max(0, int(round(seconds * 1000)))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds_part, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds_part:02d},{millis:03d}"


def _cue(current: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """A cue, flagged when any word in it was corrected by a person.

    The flag is what keeps the script pass off it. Both passes want authority
    over the same token, and a person who typed a correction outranks a script
    that merely disagrees with the transcript.
    """
    cue = caption_cue(current)
    if any(word.get("manual") for word in current):
        cue["manual"] = True
    return cue


def build_captions(
    plan: Dict[str, Any],
    resolved_segments: Sequence[Dict[str, Any]],
    max_words: int,
    max_seconds: float,
) -> Tuple[List[Dict[str, Any]], List[str], List[str]]:
    takes = plan["takes"]
    loaded: Dict[str, List[Dict[str, Any]]] = {}
    skipped: List[str] = []
    corrections = plan.get("caption_corrections") or []
    refusals: List[str] = []
    for take_id, take in takes.items():
        words_value = take.get("words")
        if not words_value:
            skipped.append(str(take_id))
            continue
        words_path = repo_path(words_value)
        if not words_path.exists():
            skipped.append(str(take_id))
            continue
        # Corrections are applied HERE, before the words are projected onto the
        # cut and grouped into cues -- this is the last point at which a word
        # still knows which take and index it came from.
        corrected, refused = apply_corrections(
            caption_words(words_path), corrections, str(take_id))
        refusals.extend(refused)
        loaded[str(take_id)] = corrected

    mapped = map_words_to_timeline(loaded, resolved_segments)

    # A segment with `text` shows that line instead of what was said over it.
    typed = [seg for seg in resolved_segments if str(seg.get("text") or "").strip()]
    line_of: Dict[int, int] = {}
    if typed:
        for seg_index, seg in enumerate(typed):
            offset = float(seg.get("offset", 0.0))
            duration = float(seg.get("duration", 0.0))
            mapped = [w for w in mapped if not offset <= w["from"] < offset + duration]
            line = line_words(str(seg["text"]), offset, duration)
            for item in line:
                line_of[id(item)] = seg_index
            mapped.extend(line)
        mapped.sort(key=lambda w: w["from"])

    cues: List[Dict[str, Any]] = []
    current: List[Dict[str, Any]] = []
    for word in mapped:
        if not word["text"]:
            continue
        # A typed line is its own cue: never mixed with neighbouring speech or
        # with another typed line.
        crosses_line = bool(current) and (
            line_of.get(id(current[-1])) != line_of.get(id(word)))
        if current and crosses_line:
            cues.append(_cue(current))
            current = []
        would_exceed_words = len(current) >= max_words
        would_exceed_time = bool(current) and word["to"] - current[0]["from"] > max_seconds
        if current and (would_exceed_words or would_exceed_time):
            cues.append(_cue(current))
            current = []
        current.append(word)
        if sentence_end(word["text"]):
            cues.append(_cue(current))
            current = []
    if current:
        cues.append(_cue(current))
    return cues, skipped, refusals


#: Words long enough to qualify as a key word that never carry the point.
#: Mirrors render/src/layers/kinetic.ts STOP_WORDS; both are held to
#: render/src/layers/key-word-cases.json.
KEY_STOP_WORDS = frozenset({
    "the", "and", "that", "this", "with", "from", "have", "your", "what", "when",
    "then", "them", "they", "into", "just", "like", "will", "would", "there",
    "their", "about", "been", "were",
})

_NOT_ALNUM = re.compile(r"[\W_]+", re.UNICODE)
_EDGE_PUNCTUATION = re.compile(r"^[\W_]+|[\W_]+$", re.UNICODE)


def _bare(token: str) -> str:
    return _NOT_ALNUM.sub("", token)


def key_word_index(words: Sequence[str]) -> int:
    """Which word of a line is its key word, or -1. The renderer's rule.

    A port of `keyWordIndex` in render/src/layers/kinetic.ts: a word with a
    digit wins outright, else the longest word of four or more letters that is
    not a stop word, earliest on ties, punctuation ignored. A voiceover render
    shows only this word after the hook, so the two must agree -- a shared
    fixture holds both to the same cases.
    """
    stripped = [_bare(str(word)) for word in words]
    for index, word in enumerate(stripped):
        if any(ch in "0123456789" for ch in word):
            return index
    best, best_length = -1, 0
    for index, word in enumerate(stripped):
        letters = sum(1 for ch in word if ch.isalpha())
        if letters < 4 or word.lower() in KEY_STOP_WORDS:
            continue
        if letters > best_length:
            best, best_length = index, letters
    return best


#: How far under Kris's voice the clip's own sound sits (VOICEOVER-CONTRACT).
VOICEOVER_DUCK_DB = 18.0
#: A bed measured quieter than this is treated as silence and left out: a
#: silent track muxed under a silent clip measures -inf or close to it.
SILENT_BED_LUFS = -60.0
#: Text leaves this long before its segment ends, as a typed line always has.
TEXT_TAIL = 0.05


def is_voiceover_plan(plan: Dict[str, Any]) -> bool:
    """Whether this cut is driven by recorded voiceover takes.

    Read off the segments themselves: the render worker writes `voiceover` onto
    each voiced segment from the prep result, and nothing else writes it.
    """
    return any(
        isinstance(seg, dict) and seg.get("voiceover")
        for seg in plan.get("segments") or [])


def bed_gain_db(voice_i: float, bed_i: Optional[float],
                duck: float = VOICEOVER_DUCK_DB) -> Optional[float]:
    """Gain for the clip's own sound so it sits `duck` dB under the voice.

    Never lifts a bed (a quiet room stays quiet). None means leave the bed out:
    it is silence. A voice that could not be measured gets the plain duck.
    """
    if bed_i is None or not math.isfinite(bed_i) or bed_i < SILENT_BED_LUFS:
        return None
    if voice_i is None or not math.isfinite(voice_i):
        return -duck
    return min(0.0, float(voice_i) - duck - float(bed_i))


def extract_voiceover_segment(
    source: Path, start: float, end: float, hold: float, voice: Path,
    duration: float, out: Path, work_dir: Path, video_filter: str, encoder: str,
    ramp: Optional[Sequence[Sequence[float]]] = None,
) -> None:
    """One voiced segment: `duration` seconds of picture, his take on top.

    The picture is `start`-`end` of the source with no pad (the window was
    sized to his take in prep), and the last frame is held when the clip is
    shorter than the take -- held rather than slowed, so motion never looks
    wrong. The clip's own sound runs under the voice at `bed_gain_db`.
    Loudness is left to the recipe pass after the concat.

    `ramp` (edit_energy.ramp_plan's knots) slows the picture into its reveal
    and back. Only the picture: his voice is its own input, and the clip's
    sound keeps its own speed under it.
    """
    window = max(0.0, float(end) - float(start))
    # Always pad a little past the window: `-t duration` trims, and a window a
    # frame short of the take must not end the segment early.
    pad = max(float(hold), float(duration) - window, 0.0) + 0.2
    clip_args = ["-ss", f"{float(start):.3f}", "-t", f"{window:.3f}", "-i", str(source)]

    # The bed is measured on its own first, so it can be set under the voice.
    bed = work_dir / f"{out.stem}.bed.wav"
    run_command([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *clip_args,
        "-map", "0:a:0", "-vn", "-ar", "48000", "-ac", "2", str(bed),
    ])

    def integrated(path: Path) -> Optional[float]:
        try:
            return float(measure_loudness(path, -14, -1.5, 11)["input_i"])
        except (RuntimeError, KeyError, ValueError):
            return None

    voice_i = integrated(voice)
    bed_i = integrated(bed)
    bed.unlink(missing_ok=True)
    if bed_i is None:
        gain: Optional[float] = -VOICEOVER_DUCK_DB  # unmeasurable: duck it blind
    else:
        gain = bed_gain_db(voice_i if voice_i is not None else float("nan"), bed_i)

    # One encode, like every other segment, so the voiced ones concat cleanly.
    if ramp:
        video_filter = f"{ramp_filter(ramp)},{video_filter}"
    video = f"[0:v]{video_filter},tpad=stop_mode=clone:stop_duration={pad:.3f}[vid]"
    voice_chain = "[1:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,apad[v]"
    if gain is None:
        graph = f"{video};{voice_chain};[v]anull[a]"
    else:
        graph = (f"{video};{voice_chain};[0:a]aresample=48000,"
                 f"aformat=sample_fmts=fltp:channel_layouts=stereo,volume={gain:.2f}dB,apad[b];"
                 f"[v][b]amix=inputs=2:duration=longest:normalize=0[a]")
    print(f"    voiceover: voice {voice_i if voice_i is not None else 'n/a'} LUFS, "
          f"bed {bed_i if bed_i is not None else 'n/a'} LUFS, bed gain "
          f"{'dropped' if gain is None else f'{gain:.1f} dB'}")
    run_command([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *clip_args,
        "-i", str(voice), "-filter_complex", graph, "-map", "[vid]", "-map", "[a]",
        "-t", f"{float(duration):.3f}",
        "-c:v", encoder, *encoder_args(encoder), "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-avoid_negative_ts", "make_zero", str(out),
    ])


def _spoken_words(segment: Dict[str, Any]) -> List[Dict[str, Any]]:
    """His words for one voiced segment, on the take's own clock."""
    value = (segment.get("voiceover") or {}).get("words")
    if not value:
        return []
    path = repo_path(str(value))
    if not path.exists():
        return []
    out = []
    for item in caption_words(path):
        try:
            out.append({"text": str(item["word"]).strip(),
                        "start": float(item["start"]), "end": float(item["end"])})
        except (KeyError, TypeError, ValueError):
            continue
    return [w for w in out if w["text"]]


def _hook_words(text: str, spoken: Sequence[Dict[str, Any]], offset: float,
                duration: float) -> List[Dict[str, Any]]:
    """The hook's line, each word timed to when he says it if his words are
    the line's words; otherwise typed on reading time, as a typed line is."""
    tokens = text.split()
    said = [w for w in spoken if _bare(w["text"])]
    if tokens and [_bare(t).lower() for t in tokens] == [_bare(w["text"]).lower() for w in said]:
        end = offset + duration - TEXT_TAIL
        words = []
        for index, (token, word) in enumerate(zip(tokens, said)):
            start = offset + word["start"]
            stop = offset + said[index + 1]["start"] if index + 1 < len(said) else max(end, start + 0.05)
            words.append({"from": round(start, 3), "to": round(stop, 3), "text": token})
        return words
    return line_words(text, offset, duration)


def _key_word_cue(text: str, spoken: Sequence[Dict[str, Any]], offset: float,
                  duration: float) -> Optional[Dict[str, Any]]:
    """The line's key word alone, from when he says it to the segment's end.

    None when the line has no key word or he never says it -- no text is
    better than a word that arrives at the wrong moment.
    """
    tokens = text.split()
    index = key_word_index(tokens)
    if index < 0:
        return None
    key = _bare(tokens[index]).lower()
    occurrence = sum(1 for t in tokens[:index] if _bare(t).lower() == key)
    heard = [w for w in spoken if _bare(w["text"]).lower() == key]
    if not heard:
        return None
    word = heard[occurrence] if occurrence < len(heard) else heard[0]
    start = offset + word["start"]
    end = max(offset + duration - TEXT_TAIL, start + 0.05)
    label = _EDGE_PUNCTUATION.sub("", tokens[index]) or tokens[index]
    return caption_cue([{"from": start, "to": end, "text": label}])


def voiceover_captions(
    resolved_segments: Sequence[Dict[str, Any]], max_words: int = 5,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """`(burned, spoken)` cues for a voiceover cut.

    `burned` is what goes on screen: the hook's line as kinetic text, then for
    every later segment only its key word, timed to when he says it, or nothing.
    `spoken` is everything he said, for captions.srt; it is never burned in.
    """
    burned: List[Dict[str, Any]] = []
    spoken_cues: List[Dict[str, Any]] = []
    for index, segment in enumerate(resolved_segments):
        offset = float(segment.get("offset", 0.0))
        duration = float(segment.get("duration", 0.0))
        text = str(segment.get("text") or "").strip()
        said = _spoken_words(segment) if segment.get("voiceover") else []
        if index == 0:
            if text:
                words = _hook_words(text, said, offset, duration)
                if words:
                    burned.append(caption_cue(words))
        elif text and said:
            cue = _key_word_cue(text, said, offset, duration)
            if cue is not None:
                burned.append(cue)
        current: List[Dict[str, Any]] = []
        for word in said:
            current.append({"from": offset + word["start"], "to": offset + word["end"],
                            "text": word["text"]})
            if len(current) >= max_words or sentence_end(word["text"]):
                spoken_cues.append(caption_cue(current))
                current = []
        if current:
            spoken_cues.append(caption_cue(current))
    return burned, spoken_cues


#: Voice captions enter this long before the group's first word (references
#: lead by 0.0-0.2 s), never earlier than his segment starts.
CAPTION_LEAD = 0.1
#: A caption group holds at most this many words.
CAPTION_MAX_WORDS = 3
#: A pause longer than this starts a new caption group.
CAPTION_GAP = 0.5
#: A group lingers this long after its last word when nothing follows it.
CAPTION_LINGER = 0.4
#: The bracketed key word: 0.15 s fade in, 0.8 s hold, 0.15 s fade out.
KEY_WORD_SECONDS = 0.15 + 0.8 + 0.15
#: A proof card cuts in this long before the word it proves...
CARD_LEAD = 0.6
#: ...and holds this long, or to its segment's end.
CARD_HOLD = 2.5
_TRAILING_PUNCTUATION = re.compile(r"[.,!?;:]+$")
#: A key word starting this close to the cut that ends its line's segment is
#: dropped: it would land on the next shot.
KEY_WORD_CUT_GUARD = 0.3
#: A deferred proof card must still show this long inside its segment.
CARD_MIN_SECONDS = 1.0
#: A deferred caption group must still show this long.
CAPTION_MIN_SECONDS = 0.25
#: At most this many text elements on screen at once.
MAX_TEXTS = 2


def voice_mode(plan: Dict[str, Any]) -> bool:
    """Whether this cut is voiced and its style draws voice captions."""
    mode = (((plan.get("style") or {}).get("captions") or {}).get("mode"))
    return mode == "voice" and is_voiceover_plan(plan)


def _key_word_hit(text: str, said: Sequence[Dict[str, Any]]) -> Optional[Tuple[int, str]]:
    """(index into `said`, label) of the line's key word as he said it, or None."""
    tokens = text.split()
    index = key_word_index(tokens)
    if index < 0:
        return None
    key = _bare(tokens[index]).lower()
    occurrence = sum(1 for t in tokens[:index] if _bare(t).lower() == key)
    heard = [i for i, w in enumerate(said) if _bare(w["text"]).lower() == key]
    if not heard:
        return None
    label = _EDGE_PUNCTUATION.sub("", tokens[index]) or tokens[index]
    return (heard[occurrence] if occurrence < len(heard) else heard[0]), label


def _card_cue(card: Dict[str, str], said: Sequence[Dict[str, Any]], offset: float,
              duration: float) -> Dict[str, Any]:
    """The card on the cut's clock: CARD_LEAD before the first word of its
    number (or text) that he says, else at its segment's start; held CARD_HOLD
    or to the segment's end."""
    end = offset + duration
    start = offset
    probe = card.get("number") or card.get("text") or ""
    wanted = {_bare(t).lower() for t in probe.split() if _bare(t)}
    hit = next((w for w in said if _bare(w["text"]).lower() in wanted), None)
    if hit is not None:
        start = max(offset, offset + hit["start"] - CARD_LEAD)
    return {"from": round(start, 3), "to": round(min(start + CARD_HOLD, end), 3), **card}


Window = Tuple[float, float]


def _overlaps(windows: Sequence[Window], other: Sequence[Window]) -> List[Window]:
    """Every non-empty intersection of a window in one list with one in the other."""
    out = []
    for a0, a1 in windows:
        for b0, b1 in other:
            lo, hi = max(a0, b0), min(a1, b1)
            if hi > lo:
                out.append((lo, hi))
    return out


def _first_free(blocked: Sequence[Window], start: float, end: float,
                min_len: float) -> Optional[Window]:
    """The earliest stretch of [start, end) clear of `blocked` lasting at
    least `min_len`, or None."""
    cursor = start
    for lo, hi in sorted(blocked):
        if hi <= cursor:
            continue
        if lo > cursor and min(lo, end) - cursor >= min_len - 1e-9:
            return cursor, min(lo, end)
        cursor = max(cursor, hi)
        if cursor >= end:
            return None
    return (cursor, end) if end - cursor >= min_len - 1e-9 else None


def hook_window(resolved_segments: Sequence[Dict[str, Any]], style: Optional[Dict[str, Any]],
                hook: str) -> Optional[Window]:
    """When the hook title shows: from 0 to the first cut at or after
    `minSeconds` (or the whole reel). None when the style draws no title."""
    spec = (style or {}).get("hookTitle")
    if not isinstance(spec, dict) or spec.get("enabled") is False or not hook:
        return None
    total = sum(float(s.get("duration", 0.0)) for s in resolved_segments)
    if spec.get("hold") == "reel":
        return 0.0, round(total, 3)
    floor = float(spec.get("minSeconds", 3))
    cuts = [float(s.get("offset", 0.0)) for s in resolved_segments
            if float(s.get("offset", 0.0)) >= floor - 1e-6]
    return 0.0, round(min(cuts) if cuts else total, 3)


def text_count_at(props: Dict[str, Any], time: float) -> int:
    """How many text elements a voice-style reel shows at `time` (seconds)."""
    count = 0
    window = props.get("hookWindow")
    if window and window["from"] <= time < window["to"]:
        count += 1
    for key in ("keyWords", "cards", "captions"):
        count += sum(1 for cue in props.get(key) or [] if cue["from"] <= time < cue["to"])
    return count


def voice_proof_props(resolved_segments: Sequence[Dict[str, Any]],
                      style: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """What the "Voice and proof" style draws over a voiced cut.

    - `captions`: 1-3 word groups of what he said, entering CAPTION_LEAD before
      the group's first word and swapping hard; only inside voiced segments,
      so never over silent b-roll. A line's key word is left out of them, and
      the hook line, which its title already shows, is not captioned.
    - `keyWords`: per line after the hook, its key word from when he says it,
      for KEY_WORD_SECONDS (clamped to the segment). The renderer brackets it.
    - `hook`: the first line, which the renderer holds as a title.
    - `cards`: each segment's proof card, timed by `_card_cue`.
    """
    groups: List[List[Dict[str, Any]]] = []
    bounds: List[Tuple[float, float]] = []  # (segment start, segment end) per group
    card_bounds: List[Window] = []
    log: List[str] = []
    key_words: List[Dict[str, Any]] = []
    cards: List[Dict[str, Any]] = []
    hook = ""
    for index, segment in enumerate(resolved_segments):
        offset = float(segment.get("offset", 0.0))
        duration = float(segment.get("duration", 0.0))
        end = offset + duration
        text = str(segment.get("text") or "").strip()
        said = _spoken_words(segment) if segment.get("voiceover") else []
        if index == 0:
            hook = text
        skip = -1
        if index > 0 and text and said:
            hit = _key_word_hit(text, said)
            if hit is not None:
                skip, label = hit
                start = offset + said[skip]["start"]
                if start >= end - KEY_WORD_CUT_GUARD:
                    # It would land on the next shot. Still kept out of the
                    # captions: the line's word is not shown twice either way.
                    log.append(f"dropped key word {label!r} at {start:.3f}s: "
                               f"within {KEY_WORD_CUT_GUARD}s of the cut at {end:.3f}s")
                else:
                    key_words.append({"from": round(start, 3),
                                      "to": round(min(start + KEY_WORD_SECONDS, end), 3),
                                      "text": label})
        card = proof_card(segment.get("card"))
        if card:
            cards.append(_card_cue(card, said, offset, duration))
            card_bounds.append((offset, end))

        current: List[Dict[str, Any]] = []

        def flush() -> None:
            if current:
                groups.append(list(current))
                bounds.append((offset, end))
                current.clear()

        # The hook's words are its title; captioning them too would put the
        # same line on screen twice.
        for position, word in enumerate(said if index > 0 else []):
            if position == skip:
                flush()
                continue
            label = _TRAILING_PUNCTUATION.sub("", word["text"]) or word["text"]
            item = {"from": offset + word["start"], "to": offset + word["end"], "text": label}
            if current and item["from"] - current[-1]["to"] > CAPTION_GAP:
                flush()
            current.append(item)
            if len(current) >= CAPTION_MAX_WORDS or sentence_end(word["text"]):
                flush()
        flush()

    captions: List[Dict[str, Any]] = []
    for position, (words, (seg_start, seg_end)) in enumerate(zip(groups, bounds)):
        start = max(seg_start, words[0]["from"] - CAPTION_LEAD)
        stop = min(words[-1]["to"] + CAPTION_LINGER, seg_end - TEXT_TAIL)
        if position + 1 < len(groups):
            following = groups[position + 1][0]["from"] - CAPTION_LEAD
            following = max(bounds[position + 1][0], following)
            stop = min(stop, following)
        stop = max(stop, start + 0.05)
        cue = caption_cue(words)
        cue["from"], cue["to"] = round(start, 3), round(stop, 3)
        captions.append(cue)

    # At most MAX_TEXTS at once, by priority hook title > key word > card >
    # caption. A lower one is deferred inside its own window if it still fits
    # there, else dropped; both are logged.
    window = hook_window(resolved_segments, style, hook)
    hooks = [window] if window else []
    keys = [(k["from"], k["to"]) for k in key_words]
    placed_cards: List[Dict[str, Any]] = []
    for card, (_seg_start, seg_end) in zip(cards, card_bounds):
        blocked = _overlaps(hooks, keys)  # hook + key word leave no room
        free = _first_free(blocked, card["from"], seg_end, CARD_MIN_SECONDS)
        name = card.get("number") or card.get("text") or card.get("label")
        if free is None:
            log.append(f"dropped card {name!r}: no {CARD_MIN_SECONDS}s clear of "
                       f"the hook title and a key word in its segment")
            continue
        if free[0] > card["from"]:
            log.append(f"deferred card {name!r} {card['from']:.3f}s -> {free[0]:.3f}s")
        start = free[0]
        placed_cards.append({**card, "from": round(start, 3),
                             "to": round(min(start + CARD_HOLD, free[1]), 3)})
    shown_cards = [(c["from"], c["to"]) for c in placed_cards]
    blocked = keys + _overlaps(hooks, shown_cards)
    placed_captions: List[Dict[str, Any]] = []
    for cue in captions:
        free = _first_free(blocked, cue["from"], cue["to"], CAPTION_MIN_SECONDS)
        if free is None:
            log.append(f"dropped caption {cue['text']!r} at {cue['from']:.3f}s")
            continue
        if free[0] > cue["from"]:
            log.append(f"deferred caption {cue['text']!r} to {free[0]:.3f}-{free[1]:.3f}s")
        elif free[1] < cue["to"]:
            log.append(f"cut short caption {cue['text']!r} to {free[0]:.3f}-{free[1]:.3f}s")
        placed_captions.append({**cue, "from": round(free[0], 3), "to": round(free[1], 3)})

    out: Dict[str, Any] = {"captions": placed_captions, "keyWords": key_words, "hook": hook,
                           "cards": placed_cards, "log": log}
    if window:
        out["hookWindow"] = {"from": window[0], "to": window[1]}
    return out


def write_captions(build_dir: Path, cues: Sequence[Dict[str, Any]],
                   srt_cues: Optional[Sequence[Dict[str, Any]]] = None) -> None:
    """captions.json is what the reel shows; captions.srt what was said.

    The same list for every cut but a voiceover one, whose srt carries his
    whole lines for accessibility while the reel shows only key words.
    """
    srt_blocks: List[str] = []
    for index, cue in enumerate(cues if srt_cues is None else srt_cues, start=1):
        srt_blocks.append(
            f"{index}\n{format_srt_time(cue['from'])} --> {format_srt_time(cue['to'])}\n"
            f"{cue['text']}\n"
        )
    (build_dir / "captions.srt").write_text("\n".join(srt_blocks), encoding="utf-8")
    write_json(build_dir / "captions.json", list(cues))


def loudness_targets(plan: Dict[str, Any]) -> Tuple[float, float, float]:
    values = plan.get("loudness", {})
    return float(values.get("i", -14)), float(values.get("tp", -1.5)), float(values.get("lra", 11))


# Keys ffmpeg's analysis pass returns that its second pass consumes. Named
# rather than inlined so a measurement missing any one of them falls back to
# one pass instead of building a filter ffmpeg rejects at runtime.
MEASURED_KEYS = ("input_i", "input_tp", "input_lra", "input_thresh")


def loudnorm_filter(
    target_i: float,
    target_tp: float,
    target_lra: float,
    measured: Optional[Dict[str, float]] = None,
) -> str:
    """The loudnorm filter string, two-pass when a measurement is available.

    One pass does not hit the target, and the tolerance verify.py holds it to is
    +/-1.0. Without the file's statistics up front, loudnorm runs its dynamic
    mode blind: it normalises the opening seconds on incomplete gating data and
    never fully recovers, which on a short reel is most of the file. Measured on
    a 12s cut: -15.86 LUFS against a -14 target, 1.86 off and a hard verify
    failure -- and its true peak came out at -1.30, past the -1.5 ceiling that
    same pass was asked to hold. Feeding the analysis pass's numbers back in
    took the identical file to -14.17.

    `linear=true` asks for one constant gain over the whole file, which is what
    keeps speech dynamics intact. ffmpeg falls back to its dynamic mode on its
    own when that gain would breach the true-peak ceiling, so this is a
    preference, not a promise -- and dynamic *with* the measurements is still
    far closer than dynamic without them.

    `offset` is pass one's `target_offset`, ffmpeg's own correction for the gap
    between what it predicts and what it measures. It is optional in a way the
    other four are not: without it the second pass still runs correctly, just
    slightly less accurately, so a measurement that lacks it is still worth
    using.
    """
    base = f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}"
    if not measured or any(key not in measured for key in MEASURED_KEYS):
        return base
    parts = [
        base,
        f"measured_I={measured['input_i']}",
        f"measured_TP={measured['input_tp']}",
        f"measured_LRA={measured['input_lra']}",
        f"measured_thresh={measured['input_thresh']}",
    ]
    if "target_offset" in measured:
        parts.append(f"offset={measured['target_offset']}")
    parts.append("linear=true")
    return ":".join(parts)


#: How close a recipe render's cut must land to its loudness target before
#: assembly stops correcting it. Half of verify.py's +/-1.0, so a cut that
#: passes here is not one measurement wobble away from failing there.
LOUDNESS_TOLERANCE = 0.5
LOUDNESS_PASSES = 4
#: How far under the true-peak target the limiter holds sample peaks. It
#: limits at 4x the sample rate, which catches most inter-sample peaks; this
#: margin covers the rest and the AAC encode. Measured on the ornaments
#: wildcard cut: true peak -1.36 to -1.49 dBTP across passes.
LIMITER_MARGIN_DB = 0.5


def loudness_enforced(plan: Dict[str, Any]) -> bool:
    """Whether this cut is corrected onto its loudness target after assembly.

    Only a style recipe render. Its segments are process b-roll -- tools,
    machines, a quiet room -- whose loudness range the speech-tuned two-pass
    loudnorm cannot bring to target. A talking-head cut keeps exactly the one
    normalisation it has always had.
    """
    return bool(plan.get("recipe_render"))


def limited_gain_command(source, out, gain_db: float, target_tp: float) -> List[str]:
    """ffmpeg arguments: `source` raised by `gain_db`, peaks held under `target_tp`.

    A constant gain, so the b-roll keeps its dynamics, and an oversampled
    limiter, so lifting a cut whose peaks already sit near full scale does not
    clip. loudnorm cannot do this for process b-roll: its true-peak ceiling
    forces it out of linear mode, and its dynamic mode stays short of target --
    the ornaments wildcard cut measured -16.57 LUFS, and one dynamic pass took
    it to -16.64.
    """
    limit = 10 ** ((float(target_tp) - LIMITER_MARGIN_DB) / 20)
    return [
        "-y", "-hide_banner", "-loglevel", "error", "-i", str(source),
        "-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy",
        "-af", (f"volume={float(gain_db):.2f}dB,aresample=192000,"
                f"alimiter=limit={limit:.4f}:level=disabled,aresample=48000"),
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart", str(out),
    ]


def enforce_loudness(cut, targets, measure, renormalize, keep,
                     tolerance: float = LOUDNESS_TOLERANCE,
                     passes: int = LOUDNESS_PASSES) -> float:
    """Bring `cut` within `tolerance` of its loudness target. Returns the
    final integrated loudness.

    Every pass is made from the untouched cut, `renormalize(cut, gain_db)`,
    so passes do not stack encode generations. The first asks for the whole
    shortfall; a limited cut moves less than the gain asked of it, so each
    later pass adds the shortfall its predecessor measured. The closest
    candidate is kept once, at the end, and only if it beats the cut as it
    stands. Bounded, so a file that will not converge costs a few seconds and
    is then left for verify.py to judge.

    `measure(path)`, `renormalize(path, gain_db) -> candidate` and
    `keep(candidate, path)` are the ffmpeg-facing parts, injected so the
    decision is testable on a bare interpreter.
    """
    target = float(targets[0])
    best_path, best = None, float(measure(cut)["input_i"])
    gain, last = 0.0, best
    for _ in range(passes):
        if abs(best - target) <= tolerance:
            break
        gain += target - last
        candidate = renormalize(cut, gain)
        last = float(measure(candidate)["input_i"])
        if abs(last - target) < abs(best - target):
            best_path, best = candidate, last
    if best_path is not None:
        keep(best_path, cut)
    return best


def respell_from_script(
    plan: Dict[str, Any],
    resolved_segments: Sequence[Dict[str, Any]],
    cues: Sequence[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], int]:
    """Spell the cues the way the attached script spells them.

    Whisper mangles brand names and proper nouns; the script has them right.
    Where alignment is confident, the script's spelling wins -- and where it is
    not, nothing happens, which is the common case and must stay cheap.

    THE CLOCK IS THE WHOLE TRICK. `align` reports each line's span in take
    time. These cues are in cut time. `correct_cues` decides which script words
    are context for which cue by overlapping the two, so they have to be on the
    same timeline first -- and getting that wrong fails silently, returning
    every cue unchanged while reporting that the pass ran.

    Returns the cues and how many changed, so the caller can say so. A count is
    the only signal that this did anything at all: a respelled cue looks exactly
    like a cue that was already right.
    """
    script = str(plan.get("script") or "").strip()
    if not script or not cues:
        return list(cues), 0

    words_by_take: Dict[str, List[Dict[str, Any]]] = {}
    for take_id, take in (plan.get("takes") or {}).items():
        value = take.get("words")
        if not value:
            continue
        path = repo_path(value)
        # Missing is tolerated for the same reason build_captions tolerates it:
        # a take with no transcript is a take with no captions, not a failed
        # assembly.
        if not path.exists():
            continue
        words_by_take[str(take_id)] = load_json(path).get("words", [])
    if not words_by_take:
        return list(cues), 0

    aligned = align(script, words_by_take)
    rows_by_take = {
        take: data.get("lines", [])
        for take, data in (aligned.get("takes") or {}).items()
    }
    # The words go with the rows: clipping a row to a segment has to count
    # words, not seconds, because the gaps between words are most of a take and
    # cutting is the act of removing them.
    rows = project_rows_to_timeline(rows_by_take, resolved_segments, words_by_take)
    if not rows:
        return list(cues), 0

    fixed = correct_cues(cues, rows)
    # A person who typed a correction outranks a script that merely disagrees
    # with the transcript. Both passes want authority over the same token; this
    # is where that is decided, and it is decided in the person's favour.
    fixed = [
        dict(original) if original.get("manual") else corrected
        for original, corrected in zip(cues, fixed)
    ]
    changed = sum(
        1 for before, after in zip(cues, fixed)
        if before.get("text") != after.get("text")
    )
    return fixed, changed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cuts", type=Path)
    parser.add_argument("--encoder", choices=sorted(ENCODERS), default="libx264")
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--caption-words", type=int, default=5)
    parser.add_argument("--caption-max-seconds", type=float, default=2.4)
    parser.add_argument("--no-stage", action="store_true")
    args = parser.parse_args()
    try:
        plan_path = repo_path(str(args.cuts))
        plan = load_json(plan_path)
        slug, fps, takes, segments = validate_plan(plan)
        if args.width <= 0 or args.caption_words <= 0 or args.caption_max_seconds <= 0:
            raise ValueError("width, caption-words, and caption-max-seconds must be positive")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    build_dir = REPO_ROOT / "build" / slug
    build_dir.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="segments-", dir=str(build_dir)))
    resolved_segments: List[Dict[str, Any]] = []
    try:
        take_durations: Dict[str, float] = {}
        take_audio: Dict[str, bool] = {}
        take_sizes: Dict[str, Tuple[int, int]] = {}
        for take_id, take in takes.items():
            try:
                take_durations[take_id] = media_duration(take["_path"])
                take_audio[take_id] = has_audio(take["_path"])
                take_sizes[take_id] = display_size(take["_path"])
            except (OSError, RuntimeError, ValueError) as exc:
                raise RuntimeError(f"could not probe take {take_id}: {exc}") from exc

        pad = plan.get("pad", [0.06, 0.06])
        if not isinstance(pad, list) or len(pad) != 2:
            raise ValueError("pad must contain [before, after]")
        pad_before, pad_after = float(pad[0]), float(pad[1])
        if pad_before < 0 or pad_after < 0:
            raise ValueError("pad values cannot be negative")

        grade_filters = filter_string((plan.get("style") or {}).get("grade"))
        if grade_filters:
            print(f"Grading: {grade_filters}")

        target = normalised_target(
            args.width, takes_in_use(take_sizes, segments), str(segments[0]["take"]))
        if target is not None:
            print(f"Normalising mixed orientation to {target[0]}x{target[1]}")

        energy = energy_enabled(plan)
        if energy:
            # Voice style: cuts on action, varied pace, ramps into reveals.
            # Only voiced shots move, and never so far as to cut his words.
            motion_cache: Dict[str, Any] = {}

            def motion_of(take_id: str) -> Any:
                if take_id not in motion_cache:
                    motion_cache[take_id] = measure_motion(takes[take_id]["_path"])
                return motion_cache[take_id]

            segments, notes = plan_energy(segments, take_durations, motion_of)
            for note in notes:
                print(f"Edit energy: {note}")

        print(f"Assembling {slug}: {len(segments)} segment(s), {fps} fps, width {args.width}")
        for index, segment in enumerate(segments, start=1):
            take_id = str(segment["take"])
            source = takes[take_id]["_path"]
            source_duration = take_durations[take_id]
            source_start = float(segment["start"])
            source_end = float(segment["end"])
            padded_start = max(0.0, source_start - pad_before)
            padded_end = min(source_duration, source_end + pad_after)
            if padded_end <= padded_start:
                raise ValueError(f"segment {index - 1} has no duration after padding")
            padded_duration = padded_end - padded_start
            segment_path = work_dir / f"seg_{index:03d}.mp4"
            voiceover = segment.get("voiceover")
            if voiceover:
                # His take sets the length; the window was sized to it in prep,
                # so it is cut exactly, with no pad either side.
                take_length = number(voiceover.get("duration"), f"segment {index - 1} voiceover duration")
                print(f"  extracting voiced segment {index}: {display_path(source)} "
                      f"{source_start:.3f}-{source_end:.3f}s for {take_length:.3f}s")
                extract_voiceover_segment(
                    source=source, start=source_start, end=source_end,
                    hold=float(voiceover.get("hold") or 0.0),
                    voice=repo_path(str(voiceover["audio"])), duration=take_length,
                    out=segment_path, work_dir=work_dir,
                    video_filter=",".join(part for part in (
                        segment_scale_filter(args.width, target), f"fps={fps}",
                        grade_filters, "format=yuv420p") if part),
                    encoder=args.encoder,
                    ramp=(segment.get("ramp") or {}).get("knots"))
                resolved_segments.append({
                    **segment,
                    "padded_start": round(source_start, 3),
                    "padded_end": round(source_end, 3),
                    "duration": round(media_duration(segment_path), 3),
                    "offset": 0.0,
                })
                continue
            command = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-ss", f"{padded_start:.3f}", "-i", str(source),
                "-t", f"{padded_duration:.3f}",
                "-map", "0:v:0", "-map", "0:a:0?",
                # The grade joins the chain that already runs, so it costs no
                # extra pass -- and because cut.mp4 is also the preview, the
                # preview shows the grade, which is the point of previewing a
                # style before approving it.
                #
                # After scale, before format: grading at the output size means
                # the same filter values look the same regardless of source
                # resolution, and format=yuv420p must stay last so the pixel
                # format verify.py checks is the one that lands.
                "-vf", ",".join(
                    part for part in (
                        segment_scale_filter(args.width, target),
                        f"fps={fps}",
                        grade_filters,
                        "format=yuv420p",
                    ) if part
                ),
                "-c:v", args.encoder,
                *encoder_args(args.encoder),
                "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-avoid_negative_ts", "make_zero",
                str(segment_path),
            ]
            print(f"  extracting segment {index}: {display_path(source)} {source_start:.3f}-{source_end:.3f}s")
            run_command(command)
            measured = media_duration(segment_path)
            resolved_segments.append({
                **segment,
                "padded_start": round(padded_start, 3),
                "padded_end": round(padded_end, 3),
                "duration": round(measured, 3),
                "offset": 0.0,
            })

        offset = 0.0
        for segment in resolved_segments:
            segment["offset"] = round(offset, 3)
            offset += float(segment["duration"])
        planned_duration = round(offset, 3)

        concat_list = work_dir / "concat.txt"
        concat_list.write_text("".join(f"file '{path.name}'\n" for path in sorted(work_dir.glob("seg_*.mp4"))), encoding="utf-8")
        rough = work_dir / "rough.mp4"
        run_command([
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(concat_list),
            "-c", "copy", "-pix_fmt", "yuv420p", str(rough),
        ], cwd=work_dir)

        cut_path = build_dir / "cut.mp4"
        target_i, target_tp, target_lra = loudness_targets(plan)
        loudness_command = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(rough),
            "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy",
        ]
        if any(take_audio.values()):
            # Pass one: measure the concatenated rough, so pass two normalises
            # with its statistics rather than guessing them as it goes. A
            # measurement that fails is not worth failing an assembly over --
            # loudnorm_filter falls back to the single pass, and verify.py is
            # still the thing that decides whether the result is good enough.
            try:
                measured = measure_loudness(rough, target_i, target_tp, target_lra)
            except RuntimeError as exc:
                print(f"Loudness measurement failed, normalising in one pass: {exc}")
                measured = None
            loudness_command += [
                "-af", loudnorm_filter(target_i, target_tp, target_lra, measured),
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            ]
        loudness_command += ["-pix_fmt", "yuv420p", "-movflags", "+faststart", str(cut_path)]
        run_command(loudness_command)
        if loudness_enforced(plan) and any(take_audio.values()):
            attempts = [0]

            def renormalize(path: Path, gain_db: float) -> Path:
                attempts[0] += 1
                corrected = work_dir / f"loudness-{attempts[0]}.mp4"
                run_command(["ffmpeg", *limited_gain_command(path, corrected, gain_db, target_tp)])
                return corrected

            final_i = enforce_loudness(
                cut_path, (target_i, target_tp, target_lra),
                lambda path: measure_loudness(path, target_i, target_tp, target_lra),
                renormalize, lambda candidate, path: os.replace(candidate, path))
            print(f"Recipe loudness: {final_i:.2f} LUFS (target {target_i:.2f})")
        final_duration = media_duration(cut_path)

        for segment in resolved_segments:
            print(
                f"{resolved_segments.index(segment) + 1:02d}  {str(segment['take']):<4} "
                f"{str(segment.get('beat', '')):<12} {str(segment.get('kind', 'mechanical')):<11} "
                f"{float(segment['start']):6.2f}-{float(segment['end']):6.2f}  "
                f"{float(segment['duration']):6.3f}s  offset {float(segment['offset']):6.3f}s"
            )

        max_words, max_seconds = caption_grouping(
            plan, args.caption_words, args.caption_max_seconds)
        voice_extras: Dict[str, Any] = {}
        if voice_mode(plan):
            # "Voice and proof": captions follow his words, one bracketed key
            # word per line, the hook held as a title, proof cards when a
            # segment has one. The srt keeps everything he said.
            voice_extras = voice_proof_props(resolved_segments, plan.get("style"))
            cues = voice_extras.pop("captions")
            if energy:
                voice_extras["punchIns"] = punch_ins(
                    resolved_segments, voice_extras["keyWords"], cues)
                for punch in voice_extras["punchIns"]:
                    print(f"Edit energy: punch-in {punch['from']:.3f}-{punch['to']:.3f}s")
            for line in voice_extras.pop("log"):
                print(f"Voice text: {line}")
            _burned, spoken_cues = voiceover_captions(resolved_segments, max_words)
            skipped_takes, refusals, respelled = [], [], 0
            write_captions(build_dir, cues, srt_cues=spoken_cues)
        elif is_voiceover_plan(plan):
            # The reel shows the hook's line and then single key words; the srt
            # keeps everything he said. Nothing to respell: the text on screen
            # is the script's own.
            cues, spoken_cues = voiceover_captions(resolved_segments, max_words)
            skipped_takes, refusals, respelled = [], [], 0
            write_captions(build_dir, cues, srt_cues=spoken_cues)
        else:
            cues, skipped_takes, refusals = build_captions(
                plan, resolved_segments, max_words, max_seconds)
            cues, respelled = respell_from_script(plan, resolved_segments, cues)
            write_captions(build_dir, cues)
        if respelled:
            print(f"Script spelling: {respelled} cue(s) respelled from the script")
        for refusal in refusals:
            # Prefixed, because render_worker.py parses this output and treats a
            # line it does not recognise as blocking. A refused correction is a
            # warning: the reel is fine, one word is spelled the way whisper
            # heard it.
            print(f"Caption correction refused: {refusal}")
        for take_id in skipped_takes:
            print(f"Captions skipped for take {take_id}: no words file")

        resolved_plan = dict(plan)
        resolved_plan["segments"] = resolved_segments
        resolved_plan["planned_duration"] = planned_duration
        resolved_plan["actual_duration"] = round(final_duration, 3)
        write_json(build_dir / "cuts.resolved.json", resolved_plan)

        if not args.no_stage:
            stage_dir = REPO_ROOT / "render" / "public" / "reels" / slug
            stage_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(cut_path, stage_dir / "clip.mp4")
            props = {
                "clip": f"reels/{slug}/clip.mp4",
                "headline": str(plan.get("headline", "")),
                "captions": cues,
                "segments": render_segments(resolved_segments),
                "durationInSeconds": round(final_duration, 3),
                "fps": fps,
            }
            # Only for the voice style: absent keeps every other cut's props
            # byte-identical.
            props.update(voice_extras)
            # The style travels inside cuts.json, which is the file that already
            # holds every decision about this video -- one file reproduces one
            # reel, and a second one to keep in sync would drift.
            style = plan.get("style")
            if isinstance(style, dict) and style:
                props["style"] = style
                source = style.get("render", {}).get("sourceOrientation")
                if source:
                    props["sourceOrientation"] = source
            props["specHash"] = props_fingerprint(props)
            # Written atomically: a half-written props.json is indistinguishable
            # from a stale one to anything that reads it later.
            temporary = stage_dir / "props.json.tmp"
            write_json(temporary, props)
            os.replace(temporary, stage_dir / "props.json")
            print(f"Staged renderer inputs at {display_path(stage_dir)}")
        else:
            print("Renderer staging skipped (--no-stage)")
        print(f"Wrote {display_path(cut_path)}, captions, and resolved plan ({final_duration:.3f}s)")
        return 0
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"ERROR: assembly failed: {exc}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
