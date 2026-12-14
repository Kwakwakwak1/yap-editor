"""A recipe render's cut is held to its loudness target.

A style recipe cuts process b-roll: a heat gun, a laser, a quiet room. The
two-pass loudnorm that suits speech fell back to its dynamic mode on that and
left the ornaments cut at -18.59 LUFS against -14, a blocking verify failure on
a cut that was otherwise right. One more dynamic pass fixed that cut, but not
the wildcard's: it sat at -16.57 and a dynamic pass made it -16.64, so the
correction now lifts the cut with a constant gain under an oversampled
limiter, adding the measured shortfall each pass.

Talking-head cuts keep exactly today's behaviour: the correction is gated on
the plan's `recipe_render` flag, which only the render worker writes and only
for a recipe render.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from assemble import enforce_loudness, limited_gain_command, loudness_enforced  # noqa: E402
from common import measure_loudness  # noqa: E402


class FakeAudio:
    """A cut whose loudness responds to gain the way limited b-roll does.

    `response(gain_db)` is the loudness a candidate made from the untouched
    cut with that much gain measures. The ornaments wildcard cut measured
    -16.57 and moved only about 0.6 dB per dB of gain once its peaks were
    being limited, so one correction by the shortfall lands short.
    """

    def __init__(self, source, response):
        self.source = source
        self.response = response
        self.gains = []
        self.kept = []

    def measure(self, path):
        if path == "cut":
            return {"input_i": self.source}
        return {"input_i": self.response(float(path.split(":")[1]))}

    def renormalize(self, path, gain_db):
        assert path == "cut", "every pass starts from the untouched cut"
        self.gains.append(gain_db)
        return f"candidate:{gain_db}"

    def keep(self, candidate, path):
        self.kept.append(candidate)


TARGETS = (-14.0, -1.5, 11.0)


def limited(source, slope=0.6):
    return lambda gain: source + slope * gain


class EnforceLoudness(unittest.TestCase):
    def test_limited_broll_is_brought_within_tolerance_of_target(self):
        # The live failure: the cut sat at -16.57 and one dynamic loudnorm
        # pass measured -16.64, so the old loop gave up at once.
        audio = FakeAudio(-16.57, limited(-16.57))

        final = enforce_loudness("cut", TARGETS, audio.measure, audio.renormalize, audio.keep)

        self.assertLessEqual(abs(final - -14.0), 0.5)
        self.assertEqual(len(audio.kept), 1)
        self.assertAlmostEqual(audio.measure(audio.kept[0])["input_i"], final)

    def test_a_short_pass_asks_for_more_gain_next_time(self):
        audio = FakeAudio(-16.57, limited(-16.57))

        enforce_loudness("cut", TARGETS, audio.measure, audio.renormalize, audio.keep)

        self.assertAlmostEqual(audio.gains[0], 2.57)
        self.assertGreater(audio.gains[1], audio.gains[0])

    def test_a_cut_already_on_target_is_left_alone(self):
        audio = FakeAudio(-14.2, limited(-14.2))

        final = enforce_loudness("cut", TARGETS, audio.measure, audio.renormalize, audio.keep)

        self.assertEqual(audio.gains, [])
        self.assertEqual(audio.kept, [])
        self.assertAlmostEqual(final, -14.2)

    def test_passes_that_make_it_worse_are_thrown_away(self):
        audio = FakeAudio(-15.8, lambda gain: -15.8 - gain)

        final = enforce_loudness("cut", TARGETS, audio.measure, audio.renormalize, audio.keep)

        self.assertEqual(audio.kept, [])
        self.assertAlmostEqual(final, -15.8)

    def test_the_closest_pass_is_kept_when_none_reaches_tolerance(self):
        audio = FakeAudio(-20.0, limited(-20.0, slope=0.1))

        final = enforce_loudness("cut", TARGETS, audio.measure, audio.renormalize, audio.keep)

        self.assertEqual(len(audio.kept), 1)
        self.assertAlmostEqual(audio.measure(audio.kept[0])["input_i"], final)
        self.assertGreater(final, -20.0)

    def test_it_stops_after_a_bounded_number_of_passes(self):
        audio = FakeAudio(-20.0, limited(-20.0, slope=0.1))

        enforce_loudness("cut", TARGETS, audio.measure, audio.renormalize, audio.keep)

        self.assertLessEqual(len(audio.gains), 4)


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class RealAudioConverges(unittest.TestCase):
    """The whole correction on real audio: a machine's sustained noise with
    sharp transients -- peaks over full scale and an integrated level well
    under target. Gain alone would clip; the limiter has to hold the true
    peak while the gain lifts the rest."""

    def test_bursty_audio_lands_on_target_under_the_peak_ceiling(self):
        with tempfile.TemporaryDirectory() as tmp:
            cut = Path(tmp) / "cut.mov"
            subprocess.run([
                "ffmpeg", "-v", "error", "-y",
                "-f", "lavfi", "-i", "color=c=black:s=64x64:r=30",
                # Sustained noise carries the loudness, as a machine does;
                # a 3 ms full-scale click each second puts the true peak over
                # 0 dBTP. Measured: -19.4 LUFS, +0.3 dBTP.
                "-f", "lavfi", "-i", "anoisesrc=color=pink:amplitude=0.55:seed=7",
                "-f", "lavfi", "-i", "aevalsrc=0.97*sin(2*PI*1000*t)*lt(mod(t\\,1)\\,0.003):s=48000",
                "-filter_complex", "[1:a][2:a]amix=inputs=2:normalize=0[a]",
                "-map", "0:v", "-map", "[a]", "-t", "16",
                # Lossless and mono (an upmix costs 3 dB), so the peaks survive.
                "-c:v", "libx264", "-c:a", "pcm_s24le", "-ar", "48000",
                str(cut)], check=True)
            before = measure_loudness(cut, *TARGETS)
            self.assertLess(before["input_i"], -15.0, "the fixture must start off target")
            self.assertGreater(before["input_tp"], -1.0, "and with peaks a plain gain would clip")
            made = []

            def renormalize(path, gain_db):
                out = Path(tmp) / f"candidate-{len(made)}.mp4"
                made.append(out)
                subprocess.run(["ffmpeg", *limited_gain_command(path, out, gain_db, TARGETS[1])],
                               check=True, capture_output=True)
                return out

            kept = []
            final = enforce_loudness(
                cut, TARGETS, lambda path: measure_loudness(path, *TARGETS), renormalize,
                lambda candidate, path: kept.append(candidate))

            self.assertLessEqual(abs(final - TARGETS[0]), 0.5)
            measured = measure_loudness(kept[-1], *TARGETS)
            self.assertLessEqual(measured["input_tp"], -1.0)


class OnlyForRecipeRenders(unittest.TestCase):
    def test_a_talking_head_plan_is_not_corrected(self):
        self.assertFalse(loudness_enforced({"version": 2, "style": {"id": "kinetic-reveal"}}))

    def test_a_recipe_render_plan_is(self):
        self.assertTrue(loudness_enforced({"version": 2, "recipe_render": True}))


if __name__ == "__main__":
    unittest.main()
