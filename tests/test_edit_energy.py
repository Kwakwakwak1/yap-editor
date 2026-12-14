"""Edit energy for the "Voice and proof" style: where cuts land, how long
shots run, when the picture punches in and when it slows for a reveal.

Kris: the reels have "no personality. Blah." Part of it is the edit -- even
pacing and one slow push-in. The contract:

- a cut moves to land on action (motion starting), but a moment Kris chose
  himself only moves a little;
- list bursts run 0.5-1.8 s; otherwise no three shots in a row are within 15%
  of each other's length; his words are never cut to get there;
- the key word snaps the picture in, at most once every 3 s, never over a
  proof card or mid-word in a caption;
- a reveal ramps 100% -> 40% into its motion peak and back.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

from edit_energy import (  # noqa: E402
    BURST_MAX,
    BURST_MIN,
    CUT_SEARCH,
    MOMENT_NUDGE,
    PUNCH_GAP,
    RAMP_SLOW,
    burst_slot,
    energy_enabled,
    length_bounds,
    parse_motion,
    place_cut,
    plan_energy,
    punch_ins,
    ramp_map,
    ramp_plan,
    setpts_expr,
    vary_lengths,
)


def envelope(points, step=1 / 30, until=4.0, base=0.0):
    """A motion envelope sampled every `step`: `base` except inside the given
    `(from, to, value)` stretches."""
    out = []
    t = 0.0
    while t < until:
        value = base
        for lo, hi, v in points:
            if lo <= t < hi:
                value = v
        out.append((round(t, 4), value))
        t += step
    return out


def too_alike(a, b, c):
    def close(x, y):
        return max(x, y) <= min(x, y) * 1.15
    return close(a, b) and close(b, c) and close(a, c)


class ParseMotionTest(unittest.TestCase):
    def test_reads_time_and_difference_per_frame(self):
        text = (
            "frame:0    pts:0       pts_time:0\n"
            "lavfi.signalstats.YAVG=0.000\n"
            "frame:1    pts:512     pts_time:0.0333333\n"
            "lavfi.signalstats.YAVG=3.250\n"
            "frame:2    pts:1024    pts_time:0.0666667\n"
            "lavfi.signalstats.YAVG=12.5\n"
        )
        self.assertEqual(parse_motion(text), [(0.0, 0.0), (0.0333333, 3.25), (0.0666667, 12.5)])

    def test_ignores_lines_it_does_not_know(self):
        self.assertEqual(parse_motion("garbage\nlavfi.signalstats.YAVG=2\n"), [])


class PlaceCutTest(unittest.TestCase):
    def test_moves_the_cut_onto_the_start_of_a_movement(self):
        motion = envelope([(1.6, 2.4, 20.0)], base=0.5)
        start = place_cut(motion, start=1.0, length=2.0, lo=0.0, hi=2.0)
        self.assertAlmostEqual(start, 1.6, delta=1 / 30 + 1e-6)

    def test_an_unchosen_cut_moves_at_most_cut_search(self):
        motion = envelope([(3.5, 3.9, 20.0)], base=0.5, until=6.0)
        start = place_cut(motion, start=1.0, length=1.0, lo=0.0, hi=5.0)
        self.assertLessEqual(abs(start - 1.0), CUT_SEARCH + 1e-9)

    def test_a_chosen_moment_only_moves_a_nudge(self):
        motion = envelope([(1.6, 2.4, 20.0)], base=0.5)
        start = place_cut(motion, start=1.0, length=2.0, lo=0.0, hi=2.0, chosen=True)
        self.assertLessEqual(abs(start - 1.0), MOMENT_NUDGE + 1e-9)
        self.assertGreater(start, 1.0)  # still toward the action

    def test_a_still_shot_keeps_its_cut(self):
        motion = envelope([], base=1.0)
        self.assertEqual(place_cut(motion, start=1.0, length=2.0, lo=0.0, hi=2.0), 1.0)

    def test_a_barely_busier_moment_is_not_worth_a_move(self):
        motion = envelope([(1.5, 2.2, 1.06)], base=1.0)
        self.assertEqual(place_cut(motion, start=1.01, length=2.0, lo=0.0, hi=2.0), 1.01)

    def test_stays_inside_the_piece(self):
        motion = envelope([(0.0, 0.3, 20.0)], base=0.5)
        start = place_cut(motion, start=0.6, length=2.0, lo=0.4, hi=1.5)
        self.assertGreaterEqual(start, 0.4)

    def test_no_room_keeps_the_cut(self):
        motion = envelope([(1.6, 2.4, 20.0)], base=0.5)
        self.assertEqual(place_cut(motion, start=1.0, length=3.0, lo=1.0, hi=0.9), 1.0)


class BurstSlotTest(unittest.TestCase):
    def test_reads_both_spellings(self):
        self.assertEqual(burst_slot({"burst": "2/4"}), (2, 4))
        self.assertEqual(burst_slot({"burst": {"index": 3, "count": 4}}), (3, 4))

    def test_anything_else_is_not_a_burst(self):
        for value in (None, "", "x/4", "5/4", "0/3", {"index": 1}, True, 3):
            self.assertIsNone(burst_slot({"burst": value}), value)


class LengthBoundsTest(unittest.TestCase):
    def test_never_shorter_than_his_last_word(self):
        lo, hi = length_bounds(default=3.0, last_word_end=2.6, room=10.0, burst=False)
        self.assertGreaterEqual(lo, 2.6)
        self.assertGreater(hi, 3.0)

    def test_burst_runs_half_to_one_point_eight_seconds(self):
        lo, hi = length_bounds(default=1.1, last_word_end=0.3, room=10.0, burst=True)
        self.assertEqual((lo, hi), (BURST_MIN, BURST_MAX))

    def test_a_burst_line_longer_than_the_cap_keeps_his_words(self):
        lo, hi = length_bounds(default=2.4, last_word_end=2.1, room=10.0, burst=True)
        self.assertGreaterEqual(lo, 2.1)
        self.assertEqual(lo, hi)

    def test_room_caps_the_extension(self):
        _lo, hi = length_bounds(default=3.0, last_word_end=2.0, room=3.1, burst=False)
        self.assertLessEqual(hi, 3.1)


class VaryLengthsTest(unittest.TestCase):
    def test_breaks_every_run_of_three_alike(self):
        lengths = [3.0, 3.1, 2.9, 3.0, 3.05, 3.0]
        bounds = [(2.0, 3.6)] * 6
        out = vary_lengths(lengths, bounds)
        for i in range(2, len(out)):
            self.assertFalse(too_alike(*out[i - 2:i + 1]), out)
        for value, (lo, hi) in zip(out, bounds):
            self.assertTrue(lo - 1e-9 <= value <= hi + 1e-9)

    def test_leaves_varied_lengths_alone(self):
        lengths = [1.6, 3.4, 2.2, 4.0]
        self.assertEqual(vary_lengths(lengths, [(0.5, 5.0)] * 4), lengths)

    def test_fixed_lengths_are_never_moved(self):
        lengths = [3.0, 3.0, 3.0]
        self.assertEqual(vary_lengths(lengths, [(3.0, 3.0)] * 3), lengths)

    def test_moves_the_one_that_can_move(self):
        out = vary_lengths([3.0, 3.0, 3.0], [(3.0, 3.0), (3.0, 3.0), (2.0, 4.0)])
        self.assertEqual(out[:2], [3.0, 3.0])
        self.assertFalse(too_alike(*out))

    def test_starts_inside_bounds(self):
        # A burst planned at 2.5 s is brought into 0.5-1.8 even when nothing
        # else around it is alike.
        out = vary_lengths([4.0, 2.5, 1.0], [(1.0, 5.0), (BURST_MIN, BURST_MAX), (0.5, 3.0)])
        self.assertLessEqual(out[1], BURST_MAX)


class RampTest(unittest.TestCase):
    def test_the_peak_shows_at_the_slowest_moment(self):
        plan = ramp_plan(length=3.0, peak=1.5)
        self.assertIsNotNone(plan)
        self.assertAlmostEqual(ramp_map(plan["knots"], plan["peak"] - plan["shift"]),
                               plan["center"], places=2)

    def test_the_slow_part_runs_at_forty_percent(self):
        plan = ramp_plan(length=3.0, peak=1.5)
        c = plan["center"]
        knots = plan["knots"]
        # Output time per source second, around the centre: 1 / 0.4.
        src_a = next(s for s, u in zip(*_inverse(knots)) if u >= c - 0.1)
        src_b = next(s for s, u in zip(*_inverse(knots)) if u >= c + 0.1)
        self.assertAlmostEqual(0.2 / (src_b - src_a), 1 / RAMP_SLOW, delta=0.15)

    def test_back_to_full_speed_after(self):
        plan = ramp_plan(length=3.0, peak=1.0)
        knots = plan["knots"]
        last_s, last_u = knots[-1]
        self.assertAlmostEqual(ramp_map(knots, last_s + 0.5) - last_u, 0.5, places=6)
        self.assertGreaterEqual(last_u, 0)
        self.assertLessEqual(last_u, 3.0 + 1e-6)

    def test_too_short_for_a_ramp(self):
        self.assertIsNone(ramp_plan(length=0.8, peak=0.4))

    def test_setpts_expression_matches_the_map(self):
        plan = ramp_plan(length=3.0, peak=1.2)
        expr = setpts_expr(plan["knots"])
        # eval is safe here: the string is our own generated arithmetic of
        # if(), lt(), T and numbers, evaluated with no builtins.
        for t in (0.0, 0.3, 0.9, 1.1, 1.4, 2.0, 2.9):
            got = eval(expr.replace("if(", "_if(").replace("T", str(t)),  # noqa: S307
                       {"_if": lambda c, a, b: a if c else b, "lt": lambda a, b: a < b})
            self.assertAlmostEqual(got, ramp_map(plan["knots"], t), places=5)


def _inverse(knots, step=0.005):
    """Sample source -> output densely, for the slope check."""
    srcs, outs = [], []
    s = 0.0
    while s < knots[-1][0]:
        srcs.append(s)
        outs.append(ramp_map(knots, s))
        s += step
    return srcs, outs


class PunchInsTest(unittest.TestCase):
    def segments(self, *specs):
        out, offset = [], 0.0
        for duration, extra in specs:
            out.append({"offset": offset, "duration": duration, "voiceover": {"audio": "a"}, **extra})
            offset += duration
        return out

    def test_snaps_on_the_key_word(self):
        segs = self.segments((3.0, {}), (3.0, {}))
        got = punch_ins(segs, [{"from": 3.5, "to": 4.6, "text": "circle"}], [])
        self.assertEqual(got, [{"from": 3.5, "to": 4.6}])

    def test_at_most_one_every_three_seconds(self):
        segs = self.segments((3.0, {}), (2.0, {}), (3.0, {}))
        keys = [{"from": 3.2, "to": 4.3, "text": "a"},
                {"from": 3.2 + PUNCH_GAP - 0.1, "to": 7.0, "text": "b"},
                {"from": 3.2 + PUNCH_GAP + 0.1, "to": 7.4, "text": "c"}]
        got = punch_ins(segs, keys, [])
        self.assertEqual([p["from"] for p in got], [3.2, round(3.2 + PUNCH_GAP + 0.1, 3)])

    def test_never_on_a_segment_with_a_proof_card(self):
        segs = self.segments((3.0, {}), (3.0, {"card": {"number": "15"}}))
        self.assertEqual(punch_ins(segs, [{"from": 3.5, "to": 4.6, "text": "x"}], []), [])

    def test_never_mid_word_in_a_caption(self):
        segs = self.segments((3.0, {}), (3.0, {}))
        caption = {"from": 3.3, "to": 4.0, "text": "on the",
                   "words": [{"from": 3.4, "to": 3.6, "text": "on"}]}
        self.assertEqual(punch_ins(segs, [{"from": 3.5, "to": 4.6, "text": "x"}], [caption]), [])

    def test_ends_with_its_segment(self):
        segs = self.segments((3.0, {}), (1.0, {}), (3.0, {}))
        got = punch_ins(segs, [{"from": 3.2, "to": 4.3, "text": "x"}], [])
        self.assertEqual(got, [{"from": 3.2, "to": 4.0}])

    def test_too_close_to_the_cut_for_snap_and_ease(self):
        segs = self.segments((3.0, {}), (3.0, {}))
        self.assertEqual(punch_ins(segs, [{"from": 5.7, "to": 6.0, "text": "x"}], []), [])


class EnergyEnabledTest(unittest.TestCase):
    def voiced(self, style):
        return {"style": style, "segments": [{"voiceover": {"audio": "a"}}]}

    def test_on_for_the_voice_style(self):
        self.assertTrue(energy_enabled(self.voiced({"captions": {"mode": "voice"}})))

    def test_off_when_the_style_turns_it_off(self):
        self.assertFalse(energy_enabled(self.voiced(
            {"captions": {"mode": "voice"}, "energy": {"enabled": False}})))

    def test_off_for_other_styles(self):
        self.assertFalse(energy_enabled(self.voiced({"captions": {"mode": "kinetic"}})))
        self.assertFalse(energy_enabled({"style": {"captions": {"mode": "voice"}},
                                         "segments": [{}]}))


class PlanEnergyTest(unittest.TestCase):
    """The whole pass over a voiced cut, motion supplied."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def voiced(self, n, start, duration, last_word, **extra):
        words = self.dir / f"w{n}.json"
        words.write_text(json.dumps({"words": [
            {"word": "first", "start": 0.1, "end": 0.4},
            {"word": "last", "start": last_word - 0.3, "end": last_word}]}))
        return {"take": f"P{n}", "start": start, "end": round(start + duration, 3),
                "voiceover": {"audio": "a.wav", "words": str(words), "duration": duration,
                              "start": start, "end": round(start + duration, 3), "hold": 0.0},
                **extra}

    def run_plan(self, segments, motion=None, pieces=None):
        pieces = pieces or {s["take"]: 8.0 for s in segments}
        motion = motion or {}
        return plan_energy(segments, pieces, lambda take: motion.get(take, envelope([], until=8.0)))

    def test_his_words_are_never_cut(self):
        segs = [self.voiced(i, 1.0, 3.0, 2.7) for i in range(5)]
        out, _notes = self.run_plan(segs)
        for seg in out:
            self.assertGreaterEqual(seg["voiceover"]["duration"], 2.7)
            self.assertAlmostEqual(seg["end"] - seg["start"], seg["voiceover"]["duration"], places=3)

    def test_no_three_alike_in_a_row(self):
        segs = [self.voiced(i, 1.0, 3.0, 2.2) for i in range(6)]
        out, _notes = self.run_plan(segs)
        lengths = [s["voiceover"]["duration"] for s in out]
        for i in range(2, len(lengths)):
            self.assertFalse(too_alike(*lengths[i - 2:i + 1]), lengths)

    def test_a_burst_shot_runs_its_burst_length(self):
        segs = [self.voiced(0, 1.0, 3.0, 2.5),
                self.voiced(1, 1.0, 1.0, 0.5, burst="1/3"),
                self.voiced(2, 1.0, 2.6, 0.6, burst="2/3"),
                self.voiced(3, 1.0, 0.7, 0.3, burst="3/3")]
        out, _notes = self.run_plan(segs)
        for seg in out[1:]:
            self.assertTrue(BURST_MIN - 1e-9 <= seg["voiceover"]["duration"] <= BURST_MAX + 1e-9,
                            seg["voiceover"]["duration"])

    def test_cut_moves_onto_action_and_keeps_its_length(self):
        segs = [self.voiced(0, 1.0, 2.5, 2.0), self.voiced(1, 1.0, 4.0, 3.4)]
        motion = {"P1": envelope([(1.6, 2.6, 20.0)], base=0.5, until=8.0)}
        out, notes = self.run_plan(segs, motion)
        self.assertAlmostEqual(out[1]["start"], 1.6, delta=0.05)
        self.assertAlmostEqual(out[1]["voiceover"]["start"], out[1]["start"], places=3)
        self.assertAlmostEqual(out[1]["end"] - out[1]["start"], out[1]["voiceover"]["duration"], places=3)
        self.assertTrue(any("cut" in n for n in notes))

    def test_a_chosen_moment_is_respected(self):
        segs = [self.voiced(0, 1.0, 2.5, 2.0),
                self.voiced(1, 1.0, 4.0, 3.4, chosen_moment=True)]
        motion = {"P1": envelope([(1.8, 2.6, 20.0)], base=0.5, until=8.0)}
        out, _notes = self.run_plan(segs, motion)
        self.assertLessEqual(abs(out[1]["start"] - 1.0), MOMENT_NUDGE + 1e-6)

    def test_a_reveal_gets_a_ramp_into_its_peak(self):
        segs = [self.voiced(0, 1.0, 2.5, 2.0),
                self.voiced(1, 1.0, 3.5, 3.0, reveal=True)]
        motion = {"P1": envelope([(2.4, 2.6, 30.0)], base=1.0, until=8.0)}
        out, notes = self.run_plan(segs, motion)
        ramp = out[1].get("ramp")
        self.assertIsNotNone(ramp)
        shown = ramp_map(ramp["knots"], ramp["peak"] - out[1]["start"])
        self.assertAlmostEqual(shown, ramp["center"], delta=0.05)
        self.assertNotIn("ramp", out[0])
        self.assertTrue(any("ramp" in n for n in notes))

    def test_a_held_clip_is_left_alone(self):
        seg = self.voiced(0, 0.0, 3.0, 2.0)
        seg["voiceover"]["hold"] = 1.0
        seg["end"] = 2.0
        seg["voiceover"]["end"] = 2.0
        out, _notes = self.run_plan([seg, self.voiced(1, 1.0, 2.0, 1.5)])
        self.assertEqual((out[0]["start"], out[0]["end"]), (0.0, 2.0))
        self.assertEqual(out[0]["voiceover"]["duration"], 3.0)

    def test_unvoiced_segments_are_never_touched(self):
        talking = {"take": "T", "start": 4.0, "end": 7.0}
        out, _notes = self.run_plan([talking, self.voiced(1, 1.0, 3.0, 2.5)])
        self.assertEqual(out[0], talking)


import shutil  # noqa: E402
import subprocess  # noqa: E402

from assemble import extract_voiceover_segment  # noqa: E402
from common import media_duration  # noqa: E402
from edit_energy import measure_motion  # noqa: E402


def _ffmpeg(*args):
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args], check=True)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class MotionOnRealMedia(unittest.TestCase):
    """The envelope comes from ffmpeg; synthetic envelopes cannot catch a
    filter chain that measures nothing."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_still_then_a_movement_puts_the_cut_on_the_movement(self):
        clip = self.dir / "still-then-move.mp4"
        _ffmpeg("-f", "lavfi", "-i", "color=c=gray:size=320x568:rate=30:duration=1.5",
                "-f", "lavfi", "-i", "testsrc2=size=320x568:rate=30:duration=2.5",
                "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0,format=yuv420p[v]",
                "-map", "[v]", "-c:v", "libx264", str(clip))
        motion = measure_motion(clip)
        self.assertGreater(len(motion), 100)
        self.assertEqual(max(v for t, v in motion if t < 1.4), 0.0)
        start = place_cut(motion, start=1.0, length=2.0, lo=0.0, hi=1.9)
        self.assertAlmostEqual(start, 1.5, delta=0.07)

    def test_a_ramped_segment_keeps_its_length_and_slows_in_the_middle(self):
        clip = self.dir / "clip.mp4"
        _ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x568:rate=30:duration=4",
                "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000:duration=4",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(clip))
        voice = self.dir / "voice.wav"
        _ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2.5",
                "-ac", "1", str(voice))
        plan = ramp_plan(length=3.0, peak=1.4)
        out = self.dir / "seg.mp4"
        extract_voiceover_segment(
            source=clip, start=0.3, end=3.3, hold=0.0, voice=voice, duration=3.0, out=out,
            work_dir=self.dir, video_filter="scale=320:-2,fps=30,format=yuv420p",
            encoder="libx264", ramp=plan["knots"])
        self.assertAlmostEqual(media_duration(out), 3.0, delta=0.05)
        motion = measure_motion(out)
        c = plan["center"]
        repeats_slow = sum(1 for t, v in motion if abs(t - c) < 0.25 and v < 0.5)
        repeats_full = sum(1 for t, v in motion if 0.05 < t < 0.6 and v < 0.5)
        self.assertGreaterEqual(repeats_slow, 5)
        self.assertEqual(repeats_full, 0)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class AssembleWithEnergy(unittest.TestCase):
    """assemble.py end to end: three voiced shots of the same length."""

    SLUG = "test-edit-energy-e2e"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.build = ROOT / "build" / self.SLUG
        shutil.rmtree(self.build, ignore_errors=True)
        segments = []
        takes = {}
        for n in range(3):
            name = "ABC"[n]
            _ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x568:rate=30:duration=5",
                    "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000:duration=5",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    str(d / f"{name}.mp4"))
            _ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2.0",
                    "-af", "volume=-12dB", "-ac", "1", str(d / f"vo-{n}.wav"))
            (d / f"vo-{n}.words.json").write_text(json.dumps({"words": [
                {"word": "Some", "start": 0.0, "end": 0.4},
                {"word": "words.", "start": 0.5, "end": 1.6}]}))
            takes[name] = {"path": str(d / f"{name}.mp4")}
            segments.append({"take": name, "start": 1.0, "end": 3.25, "kind": "structural",
                             "reason": "shot", "text": "Some words.",
                             "voiceover": {"audio": str(d / f"vo-{n}.wav"),
                                           "words": str(d / f"vo-{n}.words.json"),
                                           "duration": 2.25, "hold": 0.0}})
        self.plan = {"version": 2, "slug": self.SLUG, "fps": 30, "pad": [0.07, 0.07],
                     "loudness": {"i": -14, "tp": -1.5, "lra": 11}, "recipe_render": True,
                     "style": {"captions": {"mode": "voice"}},
                     "takes": takes, "segments": segments}
        self.dir = d

    def tearDown(self):
        shutil.rmtree(self.build, ignore_errors=True)
        self.tmp.cleanup()

    def assemble(self, plan):
        path = self.dir / "cuts.json"
        path.write_text(json.dumps(plan))
        proc = subprocess.run(
            [sys.executable, "pipeline/assemble.py", str(path), "--width", "320", "--no-stage"],
            cwd=str(ROOT), capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        resolved = json.loads((self.build / "cuts.resolved.json").read_text())
        return proc.stdout, [s["duration"] for s in resolved["segments"]]

    def test_three_alike_shots_come_out_varied_and_his_words_fit(self):
        out, lengths = self.assemble(self.plan)
        self.assertFalse(too_alike(*lengths), lengths)
        self.assertGreaterEqual(min(lengths), 1.6 + 0.1)
        self.assertIn("Edit energy:", out)

    def test_a_style_can_turn_it_off(self):
        plan = json.loads(json.dumps(self.plan))
        plan["style"]["energy"] = {"enabled": False}
        out, lengths = self.assemble(plan)
        for value in lengths:
            self.assertAlmostEqual(value, 2.25, delta=0.05)
        self.assertNotIn("Edit energy:", out)


if __name__ == "__main__":
    unittest.main()
