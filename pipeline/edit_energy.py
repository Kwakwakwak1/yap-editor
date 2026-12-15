#!/usr/bin/env python3
"""Edit energy for a voiced "Voice and proof" cut.

Kris on the rendered reels: "no personality. Blah." One cause he picked is the
edit itself -- every shot about the same length, one slow push-in, cuts that
land wherever the window happened to be centred. The reference reels
(`~/Movies/reference-reels/2026-12-14/`) change pace, burst through lists in
0.5-1.8 s shots, and punch in on the word that matters. This module decides
those things; assemble.py and the renderer carry them out.

- **Cut on action.** A voiced shot's window slides inside its piece so the
  cut lands as a movement starts (frame difference on a small grey proxy).
  A moment Kris chose himself (`chosen_moment`) only moves MOMENT_NUDGE.
- **Pace.** Writer burst shots (`burst: "n/count"`) run BURST_MIN-BURST_MAX;
  otherwise no three shots in a row are within 15% of each other. Lengths
  only move inside his take's window: never shorter than his last word plus
  WORD_MARGIN, so his words are never cut.
- **Speed ramp.** A reveal (or `step_end`) shot slows 100% -> RAMP_SLOW into
  its motion peak and back, picture only. His voice is a separate track and
  the clip's own sound keeps its speed under it.
- **Punch-in.** On the line's key word, at most one per PUNCH_GAP, never on a
  shot with a proof card and never while a caption is mid-word. The renderer
  draws the snap (see render/src/layers/voice.ts `punchInScale`).

Unvoiced segments -- Kris talking on camera with his own sound -- are never
moved or re-timed: that is where a cut could land inside a word.

No sound effects: Kris asked for energy in the edit, not whooshes.

STDLIB AND FFMPEG ONLY, like the rest of the pipeline.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

Motion = List[Tuple[float, float]]

#: How far an unchosen cut may move to find the action. The piece around it
#: (claim.py PIECE_LEAD) bounds it further.
CUT_SEARCH = 0.9
#: How far a moment Kris picked may move.
MOMENT_NUDGE = 0.3
#: The stretch after a cut that should hold the movement.
MOTION_LOOK = 0.35
#: A move must improve the score by this much (on a 0-1 scale) to be worth
#: making; a still or evenly busy shot keeps its cut.
MIN_GAIN = 0.1
#: Each second moved costs this much score, so ties stay put.
MOVE_COST = 0.05
#: A window ends this far before its piece does (the duration is rounded).
END_MARGIN = 0.05

BURST_MIN = 0.5
BURST_MAX = 1.8
#: Three shots in a row are "alike" when each is within this of the others.
ALIKE = 0.15
#: When a shot is changed to break a run, it is made this different, so frame
#: rounding cannot pull it back inside ALIKE.
VARY_RATIO = 1.2
#: A voiced shot never ends sooner than this after his last word.
WORD_MARGIN = 0.15
#: How much longer than his take (plus its tail) a voiced shot may run.
EXTEND_MAX = 0.6

RAMP_SLOW = 0.4
RAMP_IN = 0.25
RAMP_HOLD = 0.5
RAMP_OUT = 0.35
#: The ramp starts at least this far into the shot, so the cut itself reads.
RAMP_LEAD = 0.15
#: Each speed change is drawn as this many straight pieces.
RAMP_STEPS = 4

#: At most one punch-in per this many seconds.
PUNCH_GAP = 3.0
#: A punch needs this long before its shot ends: 4 frames in, a hold, 10 out.
PUNCH_MIN = 0.5


# -- motion ------------------------------------------------------------------

_FRAME = re.compile(r"pts_time:\s*([-0-9.eE+]+)")
_VALUE = re.compile(r"lavfi\.signalstats\.YAVG=([-0-9.eE+]+)")


def parse_motion(text: str) -> Motion:
    """`(time, difference)` per frame from ffmpeg's `metadata=print`."""
    out: Motion = []
    time: Optional[float] = None
    for line in text.splitlines():
        frame = _FRAME.search(line)
        if frame:
            time = float(frame.group(1))
            continue
        value = _VALUE.search(line)
        if value and time is not None:
            out.append((round(time, 7), float(value.group(1))))
            time = None
    return out


def motion_args(path: Path) -> List[str]:
    """ffmpeg arguments that print each frame's mean difference from the one
    before, measured on a 96 px wide grey proxy at 30 fps."""
    return ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(path),
            "-an", "-vf",
            "fps=30,scale=96:-2,format=gray,tblend=all_mode=difference,signalstats,"
            "metadata=print:key=lavfi.signalstats.YAVG:file=-",
            "-f", "null", "-"]


def measure_motion(path: Path) -> Motion:
    """The motion envelope of one piece. Empty when ffmpeg cannot read it,
    which leaves every cut where prep put it."""
    proc = subprocess.run(motion_args(path), capture_output=True, text=True)
    if proc.returncode != 0:
        return []
    return parse_motion(proc.stdout)


def _mean(motion: Motion, lo: float, hi: float) -> float:
    values = [v for t, v in motion if lo <= t < hi]
    return sum(values) / len(values) if values else 0.0


def place_cut(motion: Motion, start: float, length: float, lo: float, hi: float,
              chosen: bool = False) -> float:
    """Where a shot's window should start so its cut lands on action.

    Scores each candidate start by how much movement the first MOTION_LOOK
    seconds hold, less half of what the stretch just before it held (a cut
    into a movement already under way is weaker than one on its start), less
    MOVE_COST per second moved. `lo`-`hi` is where the start may be inside
    its piece; `chosen` limits the move to MOMENT_NUDGE.
    """
    slack = MOMENT_NUDGE if chosen else CUT_SEARCH
    a, b = max(lo, start - slack), min(hi, start + slack)
    if b < a or not motion:
        return start
    peak = max(v for _t, v in motion)
    if peak <= 0:
        return start

    def score(c: float) -> float:
        after = _mean(motion, c, c + MOTION_LOOK) / peak
        before = _mean(motion, c - MOTION_LOOK, c) / peak
        return after - 0.5 * before - MOVE_COST * abs(c - start)

    candidates = [t for t, _v in motion if a - 1e-9 <= t <= b + 1e-9]
    if not candidates:
        return start
    here = score(start) if lo <= start <= hi else float("-inf")
    best = max(candidates, key=score)
    if score(best) - here < MIN_GAIN:
        return start
    return round(best, 3)


def motion_peak(motion: Motion, lo: float, hi: float) -> Optional[float]:
    """The time of the most movement in `lo`-`hi`, smoothed over 3 frames."""
    inside = [(t, v) for t, v in motion if lo <= t < hi]
    if len(inside) < 3:
        return None
    smooth = [(inside[i][0], (inside[i - 1][1] + inside[i][1] + inside[i + 1][1]) / 3)
              for i in range(1, len(inside) - 1)]
    t, v = max(smooth, key=lambda item: item[1])
    return t if v > 0 else None


# -- pace --------------------------------------------------------------------

def burst_slot(segment: Dict[str, Any]) -> Optional[Tuple[int, int]]:
    """`(n, count)` for a writer burst shot (`"n/count"` or an object), else None."""
    value = segment.get("burst")
    n = count = None
    if isinstance(value, str):
        match = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", value)
        if match:
            n, count = int(match.group(1)), int(match.group(2))
    elif isinstance(value, dict):
        n, count = value.get("index"), value.get("count")
        if isinstance(n, bool) or isinstance(count, bool) \
                or not isinstance(n, int) or not isinstance(count, int):
            return None
    if n is None or count is None or not 1 <= n <= count:
        return None
    return n, count


def length_bounds(default: float, last_word_end: float, room: float,
                  burst: bool) -> Tuple[float, float]:
    """How short and how long a voiced shot may run.

    Never shorter than his last word plus WORD_MARGIN; a burst shot runs
    BURST_MIN-BURST_MAX unless his line is longer, in which case it runs
    exactly as long as his words need.
    """
    floor = min(max(last_word_end + WORD_MARGIN, 0.0), default)
    if burst:
        lo = max(floor, BURST_MIN)
        hi = min(max(room, lo), BURST_MAX)
        if hi < lo:
            return round(lo, 3), round(lo, 3)
        return round(lo, 3), round(hi, 3)
    hi = max(floor, min(default + EXTEND_MAX, room))
    return round(floor, 3), round(hi, 3)


def _alike(a: float, b: float) -> bool:
    return max(a, b) <= min(a, b) * (1 + ALIKE) + 1e-9


def _alike3(values: Sequence[float]) -> bool:
    a, b, c = values
    return _alike(a, b) and _alike(b, c) and _alike(a, c)


def vary_lengths(lengths: Sequence[float], bounds: Sequence[Tuple[float, float]]) -> List[float]:
    """Lengths with no three in a row alike, each kept inside its bounds.

    Walks left to right; where three in a row are alike, changes the one of
    them that needs the smallest move (shortening preferred: it trims his
    trailing silence, where lengthening adds a pause) to VARY_RATIO from a
    neighbour, without making an earlier run alike again. A run nothing can
    break is left as it is.
    """
    out = [round(min(max(float(v), lo), hi), 3) for v, (lo, hi) in zip(lengths, bounds)]
    for i in range(2, len(out)):
        if not _alike3(out[i - 2:i + 1]):
            continue
        best: Optional[Tuple[float, int, float]] = None
        for j in (i, i - 1, i - 2):
            lo, hi = bounds[j]
            others = [out[k] for k in (i - 2, i - 1, i) if k != j]
            for other in others:
                for target in (other / VARY_RATIO, other * VARY_RATIO):
                    value = round(min(max(target, lo), hi), 3)
                    trial = list(out)
                    trial[j] = value
                    windows = range(max(2, j), min(i, j + 2) + 1)
                    if any(_alike3(trial[w - 2:w + 1]) for w in windows):
                        continue
                    change = value - out[j]
                    cost = abs(change) * (1.5 if change > 0 else 1.0)
                    if best is None or cost < best[0] - 1e-9:
                        best = (cost, j, value)
        if best is not None:
            out[best[1]] = best[2]
    return out


# -- speed ramp --------------------------------------------------------------

def _speed_pieces(center: float) -> List[Tuple[float, float, float, float]]:
    """`(from, to, speed at from, speed at to)` in output time, around `center`."""
    u2 = center - RAMP_HOLD / 2
    u1 = u2 - RAMP_IN
    u3 = center + RAMP_HOLD / 2
    u4 = u3 + RAMP_OUT
    return [(0.0, u1, 1.0, 1.0), (u1, u2, 1.0, RAMP_SLOW),
            (u2, u3, RAMP_SLOW, RAMP_SLOW), (u3, u4, RAMP_SLOW, 1.0)]


def ramp_plan(length: float, peak: float) -> Optional[Dict[str, Any]]:
    """A 100% -> RAMP_SLOW -> 100% ramp for a shot of `length` output seconds
    whose motion peak is `peak` source seconds after its window starts.

    Returns `knots` ((source, output) pairs of a piecewise-linear map from the
    window's source clock to the shot's clock; past the last knot it runs at
    full speed), `center` (output time of the slowest moment), `shift` (how far
    the window start must move so the peak lands on `center`), `peak`, and
    `source_length` (source seconds the shot consumes). None when the shot is
    too short to ramp.
    """
    loss_before = (1 - RAMP_SLOW) * RAMP_HOLD / 2 + (1 - RAMP_SLOW) / 2 * RAMP_IN
    lowest = RAMP_LEAD + RAMP_IN + RAMP_HOLD / 2
    highest = length - RAMP_HOLD / 2 - RAMP_OUT - 0.1
    if highest < lowest:
        return None
    center = min(max(peak + loss_before, lowest), highest)
    knots: List[Tuple[float, float]] = [(0.0, 0.0)]
    source = 0.0
    for u0, u1, s0, s1 in _speed_pieces(center):
        steps = 1 if s0 == s1 else RAMP_STEPS
        for k in range(1, steps + 1):
            a = u0 + (u1 - u0) * (k - 1) / steps
            b = u0 + (u1 - u0) * k / steps
            sa = s0 + (s1 - s0) * (a - u0) / (u1 - u0) if u1 > u0 else s0
            sb = s0 + (s1 - s0) * (b - u0) / (u1 - u0) if u1 > u0 else s1
            source += (b - a) * (sa + sb) / 2
            knots.append((round(source, 6), round(b, 6)))
    at_center = center - loss_before
    last_s, last_u = knots[-1]
    return {
        "knots": knots,
        "center": round(center, 3),
        "shift": round(peak - at_center, 3),
        "peak": peak,
        "source_length": round(last_s + (length - last_u), 3),
    }


def ramp_map(knots: Sequence[Sequence[float]], source: float) -> float:
    """Output time of `source` seconds into the window."""
    for (s0, u0), (s1, u1) in zip(knots, knots[1:]):
        if source < s1:
            return u0 + (source - s0) * (u1 - u0) / (s1 - s0)
    last_s, last_u = knots[-1]
    return last_u + (source - last_s)


def setpts_expr(knots: Sequence[Sequence[float]]) -> str:
    """`ramp_map` as an ffmpeg expression of T (seconds), for setpts."""
    pairs = list(zip(knots, knots[1:]))
    last_s, last_u = knots[-1]
    expr = f"{last_u:.6f}+(T-{last_s:.6f})"
    for (s0, u0), (s1, u1) in reversed(pairs):
        slope = (u1 - u0) / (s1 - s0)
        expr = f"if(lt(T,{s1:.6f}),{u0:.6f}+(T-{s0:.6f})*{slope:.6f},{expr})"
    return expr


def ramp_filter(knots: Sequence[Sequence[float]]) -> str:
    """The setpts filter that plays a window through its ramp, with its
    commas escaped for a filtergraph."""
    return "setpts='(" + setpts_expr(knots).replace(",", "\\,") + ")/TB'"


# -- punch-in ----------------------------------------------------------------

def _has_card(segment: Dict[str, Any]) -> bool:
    card = segment.get("card")
    return isinstance(card, dict) and any(
        isinstance(v, (str, int, float)) and not isinstance(v, bool) and str(v).strip()
        for v in card.values())


def punch_ins(segments: Sequence[Dict[str, Any]], key_words: Sequence[Dict[str, Any]],
              captions: Sequence[Dict[str, Any]]) -> List[Dict[str, float]]:
    """`{from, to}` snap zooms on the cut's clock, one per key word that may
    have one: at most one per PUNCH_GAP, none on a shot with a proof card,
    none while a caption is mid-word, and each ends with its shot."""
    out: List[Dict[str, float]] = []
    last: Optional[float] = None
    for key in sorted(key_words, key=lambda k: float(k["from"])):
        at = float(key["from"])
        segment = next((s for s in segments
                        if float(s["offset"]) <= at < float(s["offset"]) + float(s["duration"])), None)
        if segment is None or _has_card(segment):
            continue
        if last is not None and at - last < PUNCH_GAP - 1e-9:
            continue
        if any(float(w["from"]) < at < float(w["to"])
               for cue in captions for w in cue.get("words") or []):
            continue
        end = min(float(key["to"]), float(segment["offset"]) + float(segment["duration"]))
        if end - at < PUNCH_MIN - 1e-9:
            continue
        out.append({"from": round(at, 3), "to": round(end, 3)})
        last = at
    return out


# -- the pass ----------------------------------------------------------------

def energy_enabled(plan: Dict[str, Any]) -> bool:
    """On for a voiced cut in the voice style, unless its style says
    `energy.enabled: false`."""
    style = plan.get("style") or {}
    if ((style.get("captions") or {}).get("mode")) != "voice":
        return False
    if (style.get("energy") or {}).get("enabled") is False:
        return False
    return any(isinstance(s, dict) and s.get("voiceover") for s in plan.get("segments") or [])


def _last_word_end(voiceover: Dict[str, Any]) -> Optional[float]:
    value = voiceover.get("words")
    if not value:
        return None
    path = Path(str(value))
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[1] / path
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    words = data.get("words", []) if isinstance(data, dict) else []
    ends = []
    for word in words:
        try:
            ends.append(float(word["end"]))
        except (KeyError, TypeError, ValueError):
            continue
    return max(ends) if ends else None


def plan_energy(segments: Sequence[Dict[str, Any]], pieces: Dict[str, float],
                motion_of: Callable[[str], Motion]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Re-time and re-place a voiced cut's shots; returns `(segments, notes)`.

    `pieces` is each take's (piece's) length in seconds, `motion_of` its
    motion envelope. A voiced shot whose clip is shorter than his take
    (`hold`), or whose words cannot be read, keeps its length and place; an
    unvoiced shot is never touched.
    """
    out = [dict(s) for s in segments]
    notes: List[str] = []
    movable: List[bool] = []
    lengths: List[float] = []
    bounds: List[Tuple[float, float]] = []
    for seg in out:
        voiceover = seg.get("voiceover")
        if not voiceover:
            length = float(seg["end"]) - float(seg["start"])
            movable.append(False)
            lengths.append(length)
            bounds.append((length, length))
            continue
        seg["voiceover"] = dict(voiceover)
        default = float(voiceover.get("duration") or 0.0)
        last_word = _last_word_end(voiceover)
        piece = pieces.get(str(seg["take"]))
        if float(voiceover.get("hold") or 0.0) > 0 or last_word is None or not piece:
            movable.append(False)
            lengths.append(default)
            bounds.append((default, default))
            continue
        slack = MOMENT_NUDGE if seg.get("chosen_moment") else CUT_SEARCH
        room = float(piece) - END_MARGIN - max(0.0, float(seg["start"]) - slack)
        movable.append(True)
        lengths.append(default)
        bounds.append(length_bounds(default, last_word, room, burst_slot(seg) is not None))

    varied = vary_lengths(lengths, bounds)
    for index, seg in enumerate(out):
        if not movable[index]:
            continue
        voiceover = seg["voiceover"]
        length = varied[index]
        if abs(length - lengths[index]) > 1e-6:
            notes.append(f"segment {index + 1}: length {lengths[index]:.3f} -> {length:.3f}s"
                         + (" (burst)" if burst_slot(seg) else " (pace)"))
        piece_end = float(pieces[str(seg["take"])]) - END_MARGIN
        chosen = bool(seg.get("chosen_moment"))
        original = float(seg["start"])
        motion = motion_of(str(seg["take"])) or []
        start = place_cut(motion, original, length, 0.0, max(0.0, piece_end - length), chosen)
        if abs(start - original) > 1e-6:
            notes.append(f"segment {index + 1}: cut {original:.3f} -> {start:.3f}s (on action"
                         + (", his moment" if chosen else "") + ")")
        if seg.get("reveal") or seg.get("step_end"):
            peak = motion_peak(motion, start, start + length)
            plan = ramp_plan(length, peak - start) if peak is not None else None
            if plan is not None:
                slack = MOMENT_NUDGE if chosen else CUT_SEARCH
                moved = start + plan["shift"]
                moved = min(moved, original + slack, piece_end - plan["source_length"])
                moved = max(moved, original - slack, 0.0)
                start = round(moved, 3)
                seg["ramp"] = {"knots": plan["knots"], "center": plan["center"],
                               "peak": round(peak, 3)}
                notes.append(f"segment {index + 1}: ramp to {int(RAMP_SLOW * 100)}% at "
                             f"{plan['center']:.3f}s into the shot, on the motion peak at "
                             f"{peak:.3f}s")
        end = round(min(start + length, piece_end), 3)
        seg["start"], seg["end"] = round(start, 3), end
        voiceover.update(start=round(start, 3), end=end, duration=round(length, 3),
                         hold=round(max(0.0, start + length - end), 3))
    return out, notes
