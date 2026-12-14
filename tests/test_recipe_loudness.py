"""A recipe render's cut is held to its loudness target.

A style recipe cuts process b-roll: a heat gun, a laser, a quiet room. The
two-pass loudnorm that suits speech fell back to its dynamic mode on that and
left the ornaments cut at -18.59 LUFS against -14, a blocking verify failure on
a cut that was otherwise right. Re-normalising the result in one dynamic pass
measured -13.97 on the same audio.

Talking-head cuts keep exactly today's behaviour: the correction is gated on
the plan's `recipe_render` flag, which only the render worker writes and only
for a recipe render.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from assemble import enforce_loudness, loudness_enforced  # noqa: E402


class FakeAudio:
    """A cut whose loudness each re-normalisation moves to the next value."""

    def __init__(self, levels):
        self.levels = list(levels)
        self.current = self.levels.pop(0)
        self.renormalised = 0
        self.kept = []

    def measure(self, path):
        return {"input_i": self.current if path == "cut" else self.pending}

    def renormalize(self, path):
        self.renormalised += 1
        self.pending = self.levels.pop(0)
        return "candidate"

    def keep(self, candidate, path):
        self.kept.append(candidate)
        self.current = self.pending


TARGETS = (-14.0, -1.5, 11.0)


class EnforceLoudness(unittest.TestCase):
    def test_an_off_target_cut_is_renormalised_onto_the_target(self):
        audio = FakeAudio([-18.59, -13.97])

        final = enforce_loudness("cut", TARGETS, audio.measure, audio.renormalize, audio.keep)

        self.assertEqual(audio.renormalised, 1)
        self.assertAlmostEqual(final, -13.97)

    def test_a_cut_already_on_target_is_left_alone(self):
        audio = FakeAudio([-14.2])

        final = enforce_loudness("cut", TARGETS, audio.measure, audio.renormalize, audio.keep)

        self.assertEqual(audio.renormalised, 0)
        self.assertEqual(audio.kept, [])
        self.assertAlmostEqual(final, -14.2)

    def test_a_pass_that_makes_it_worse_is_thrown_away(self):
        audio = FakeAudio([-15.8, -17.0, -17.5])

        final = enforce_loudness("cut", TARGETS, audio.measure, audio.renormalize, audio.keep)

        self.assertEqual(audio.kept, [])
        self.assertAlmostEqual(final, -15.8)

    def test_it_stops_after_a_bounded_number_of_passes(self):
        audio = FakeAudio([-20.0, -18.0, -16.5, -15.5, -15.0, -14.8])

        enforce_loudness("cut", TARGETS, audio.measure, audio.renormalize, audio.keep)

        self.assertLessEqual(audio.renormalised, 3)


class OnlyForRecipeRenders(unittest.TestCase):
    def test_a_talking_head_plan_is_not_corrected(self):
        self.assertFalse(loudness_enforced({"version": 2, "style": {"id": "kinetic-reveal"}}))

    def test_a_recipe_render_plan_is(self):
        self.assertTrue(loudness_enforced({"version": 2, "recipe_render": True}))


if __name__ == "__main__":
    unittest.main()
