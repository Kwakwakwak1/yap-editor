#!/usr/bin/env python3
"""Recipe segments: on-screen lines, reveal beats, mixed orientation.

Run with:  python3 -m unittest discover -s tests
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from assemble import (  # noqa: E402
    build_captions,
    line_words,
    normalised_target,
    takes_in_use,
    render_segments,
    segment_scale_filter,
    size_from_probe,
)


def word(text: str, start: float, end: float) -> dict:
    return {"word": text, "start": start, "end": end}


def segment(take, start, end, offset, padded_start, **extra) -> dict:
    return {"take": take, "start": start, "end": end, "offset": offset,
            "padded_start": padded_start, "duration": end - start, **extra}


class LineWords(unittest.TestCase):
    def test_spaces_words_from_the_lead(self):
        words = line_words("one two three", 5.0, 2.0)
        self.assertEqual([w["from"] for w in words], [5.1, 5.32, 5.54])
        self.assertEqual([w["text"] for w in words], ["one", "two", "three"])
        self.assertEqual(words[0]["to"], 5.32)
        self.assertEqual(words[-1]["to"], 6.95)

    def test_squeezes_to_fit_a_short_segment(self):
        words = line_words(" ".join(f"w{i}" for i in range(10)), 0.0, 1.5)
        self.assertEqual(len(words), 10)
        self.assertLessEqual(words[-1]["to"], 1.45)
        self.assertGreater(words[-1]["to"], words[-1]["from"])
        for a, b in zip(words, words[1:]):
            self.assertEqual(a["to"], b["from"])

    def test_empty_text_has_no_words(self):
        self.assertEqual(line_words("   ", 0.0, 2.0), [])


class RenderSegmentsReveal(unittest.TestCase):
    def test_reveal_only_when_truthy(self):
        out = render_segments([
            {"offset": 0, "duration": 1, "reveal": True},
            {"offset": 1, "duration": 1, "reveal": False},
            {"offset": 2, "duration": 1},
        ])
        self.assertIs(out[0]["reveal"], True)
        self.assertNotIn("reveal", out[1])
        self.assertNotIn("reveal", out[2])


class BuildCaptionsLines(unittest.TestCase):
    def build(self, segments, takes_words):
        with tempfile.TemporaryDirectory() as tmp:
            takes = {}
            for take_id, words in takes_words.items():
                path = Path(tmp) / f"{take_id}.words.json"
                path.write_text(json.dumps({"words": words}), encoding="utf-8")
                takes[take_id] = {"words": str(path)}
            cues, _, _ = build_captions({"takes": takes}, segments, 5, 2.4)
            return cues

    def test_line_replaces_spoken_words_in_its_segment(self):
        a = [word("alpha", 0.0, 0.4), word("beta", 0.5, 0.9)]
        b = [word("spoken", 0.0, 0.4), word("junk", 0.5, 0.9)]
        segs = [
            segment("A", 0.0, 2.0, 0.0, 0.0),
            segment("B", 0.0, 2.0, 2.0, 0.0, text="show this"),
        ]
        cues = self.build(segs, {"A": a, "B": b})
        texts = [w["text"] for c in cues for w in c["words"]]
        self.assertEqual(texts, ["alpha", "beta", "show", "this"])
        line = [w for c in cues for w in c["words"] if w["text"] == "show"][0]
        self.assertEqual(line["from"], 2.1)

    def test_segment_without_text_is_unchanged(self):
        a = [word("alpha", 0.0, 0.4), word("beta", 0.5, 0.9)]
        plain = self.build([segment("A", 0.0, 2.0, 0.0, 0.0)], {"A": a})
        blank = self.build([segment("A", 0.0, 2.0, 0.0, 0.0, text="")], {"A": a})
        self.assertEqual(plain, blank)
        self.assertEqual([w["text"] for w in plain[0]["words"]], ["alpha", "beta"])


class TypedLineCues(unittest.TestCase):
    def test_typed_line_is_its_own_cue(self):
        a = [word("alpha", 0.0, 0.4), word("beta", 0.5, 0.9)]
        segs = [
            segment("A", 0.0, 2.0, 0.0, 0.0),
            segment("A", 0.0, 2.0, 2.0, 0.0, text="show this"),
            segment("A", 0.0, 2.0, 4.0, 0.0),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "A.words.json"
            path.write_text(json.dumps({"words": a}), encoding="utf-8")
            cues, _, _ = build_captions({"takes": {"A": {"words": str(path)}}}, segs, 5, 2.4)
        self.assertEqual(
            [c["text"] for c in cues], ["alpha beta", "show this", "alpha beta"])


class LineWordsTiny(unittest.TestCase):
    def test_short_segment_keeps_times_increasing_after_lead(self):
        words = line_words("a b c", 1.0, 0.1)
        starts = [w["from"] for w in words]
        self.assertEqual(starts, sorted(set(starts)))
        self.assertGreaterEqual(starts[0], 1.1)


class TakesInUse(unittest.TestCase):
    def test_only_referenced_takes_are_judged(self):
        sizes = {"A": (2160, 3840), "B": (3840, 2160)}
        used = takes_in_use(sizes, [{"take": "A"}, {"take": "A"}])
        self.assertEqual(used, {"A": (2160, 3840)})
        self.assertIsNone(normalised_target(1080, used, "A"))

    def test_used_mix_still_normalises(self):
        sizes = {"A": (2160, 3840), "B": (3840, 2160), "C": (3840, 2160)}
        used = takes_in_use(sizes, [{"take": "A"}, {"take": "B"}])
        self.assertEqual(set(used), {"A", "B"})
        self.assertEqual(normalised_target(1080, used, "A"), (1080, 1920))


class ScaleFilter(unittest.TestCase):
    def test_default_is_todays_string(self):
        self.assertEqual(segment_scale_filter(1080, None), "scale=1080:-2")

    def test_target_covers_and_crops(self):
        self.assertEqual(
            segment_scale_filter(1080, (1080, 1920)),
            "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920",
        )


class NormalisedTarget(unittest.TestCase):
    def test_none_when_orientation_matches(self):
        sizes = {"A": (2160, 3840), "B": (1080, 1920)}
        self.assertIsNone(normalised_target(1080, sizes, "A"))

    def test_different_portrait_ratios_normalise(self):
        # 1179x2556 (screen recording) vs 2160x3840 (camera): same orientation,
        # different aspect, so scale=W:-2 would give different heights.
        sizes = {"A": (2160, 3840), "B": (1179, 2556)}
        self.assertEqual(normalised_target(1080, sizes, "A"), (1080, 1920))

    def test_ratios_within_one_percent_are_the_same(self):
        sizes = {"A": (1080, 1920), "B": (1082, 1920)}
        self.assertIsNone(normalised_target(1080, sizes, "A"))

    def test_first_take_portrait(self):
        sizes = {"A": (2160, 3840), "B": (3840, 2160)}
        self.assertEqual(normalised_target(1080, sizes, "A"), (1080, 1920))

    def test_first_take_landscape(self):
        sizes = {"A": (3840, 2160), "B": (2160, 3840)}
        self.assertEqual(normalised_target(1080, sizes, "A"), (1080, 608))


class SizeFromProbe(unittest.TestCase):
    def probe(self, rotation=None):
        stream = {"codec_type": "video", "width": 3840, "height": 2160}
        if rotation is not None:
            stream["side_data_list"] = [{"rotation": rotation}]
        return {"streams": [{"codec_type": "audio"}, stream]}

    def test_no_rotation(self):
        self.assertEqual(size_from_probe(self.probe()), (3840, 2160))

    def test_quarter_turns_swap_axes(self):
        self.assertEqual(size_from_probe(self.probe(-90)), (2160, 3840))
        self.assertEqual(size_from_probe(self.probe(90)), (2160, 3840))

    def test_half_turn_does_not(self):
        self.assertEqual(size_from_probe(self.probe(180)), (3840, 2160))


if __name__ == "__main__":
    unittest.main()
