"""The "Voice and proof" style: what a voiced cut puts on screen.

Text follows his voice or adds a fact; it never narrates the picture. So:
- captions are 1-3 word groups of what he said, entering ~0.1 s before the
  group's first word, and only while he is speaking (never over silent b-roll);
- each line after the hook may show one bracketed key word, from the moment he
  says it, and that word is then left out of the captions;
- the hook line is a title the renderer holds;
- a proof card is drawn only when the segment has one, cutting in 0.6 s before
  the word it proves.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

from assemble import (  # noqa: E402
    CAPTION_LEAD,
    CARD_HOLD,
    CARD_LEAD,
    CARD_MIN_SECONDS,
    KEY_WORD_CUT_GUARD,
    KEY_WORD_SECONDS,
    render_segments,
    text_count_at,
    voice_mode,
    voice_proof_props,
)


def spoken(*words):
    return [{"word": w, "start": s, "end": e} for w, s, e in words]


class Fixture:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def segment(self, text, offset, duration, words, card=None):
        seg = {"take": "A", "start": 0.0, "end": duration, "text": text,
               "offset": offset, "duration": duration}
        if words is not None:
            path = self.dir / f"w{offset}.json"
            path.write_text(json.dumps({"words": words}))
            seg["voiceover"] = {"audio": "unused.wav", "words": str(path), "duration": duration}
        if card is not None:
            seg["card"] = card
        return seg

    def plan(self):
        return [
            self.segment("A sheet of plywood.", 0.0, 1.6,
                         spoken(("A", 0.0, 0.1), ("sheet", 0.1, 0.4), ("of", 0.4, 0.5),
                                ("plywood.", 0.5, 1.2))),
            self.segment("Printed, cut and finished. 15 to a sheet.", 1.6, 3.0,
                         spoken(("Printed,", 0.0, 0.4), ("cut", 0.45, 0.6), ("and", 0.6, 0.7),
                                ("finished.", 0.72, 1.2), ("15", 1.3, 1.7),
                                ("to", 1.7, 1.8), ("a", 1.8, 1.85), ("sheet.", 1.85, 2.3)),
                         card={"number": "15", "label": "per sheet"}),
            # Silent b-roll: no take.
            self.segment("", 4.6, 2.0, None),
            self.segment("A Rockler bottle. A foam roller.", 6.6, 2.5,
                         spoken(("A", 0.0, 0.1), ("Rockler", 0.1, 0.6), ("bottle.", 0.6, 1.0),
                                ("A", 1.1, 1.2), ("foam", 1.2, 1.5), ("roller.", 1.5, 2.0))),
        ]



class VoiceProofProps(Fixture, unittest.TestCase):
    # --- captions -----------------------------------------------------------

    def test_caption_groups_hold_one_to_three_words(self):
        props = voice_proof_props(self.plan())
        self.assertTrue(props["captions"])
        for cue in props["captions"]:
            self.assertGreaterEqual(len(cue["text"].split()), 1, cue)
            self.assertLessEqual(len(cue["text"].split()), 3, cue)

    def test_a_group_enters_a_tenth_before_its_first_word(self):
        plan = self.plan()
        # A line with no key word, so nothing hides its captions.
        plan[1] = self.segment("And so it is, and so on.", 1.6, 3.0,
                               spoken(("And", 0.0, 0.2), ("so", 0.2, 0.4), ("it", 0.4, 0.5),
                                      ("is,", 0.5, 0.7), ("and", 1.7, 1.8), ("so", 1.8, 1.9),
                                      ("on.", 1.9, 2.2)))
        props = voice_proof_props(plan)
        # "and so on" -- his "and" is 1.7 s into the take that starts at 1.6.
        cue = next(c for c in props["captions"] if c["text"] == "and so on")
        self.assertAlmostEqual(cue["from"], 1.6 + 1.7 - CAPTION_LEAD, places=3)
        self.assertAlmostEqual(CAPTION_LEAD, 0.1)

    def test_the_lead_never_reaches_back_before_his_segment(self):
        props = voice_proof_props(self.plan())
        # "Printed" is said at the very start of the take that starts at 1.6.
        self.assertAlmostEqual(props["captions"][0]["from"], 1.6, places=3)

    def test_the_hook_line_is_not_captioned_under_its_own_title(self):
        # The title already shows the hook's words; captioning them too puts
        # the same line on screen twice.
        cues = voice_proof_props(self.plan())["captions"]
        self.assertTrue(all(c["from"] >= 1.6 for c in cues), cues[:2])

    def test_captions_swap_hard_and_never_overlap(self):
        cues = voice_proof_props(self.plan())["captions"]
        for a, b in zip(cues, cues[1:]):
            self.assertLessEqual(a["to"], b["from"] + 1e-9, (a, b))

    def test_no_caption_over_silent_broll(self):
        cues = voice_proof_props(self.plan())["captions"]
        for cue in cues:
            self.assertFalse(cue["from"] < 6.6 and cue["to"] > 4.6, cue)

    def test_a_group_never_lingers_into_the_silent_shot_after_it(self):
        plan = self.plan()
        # His last word ends 0.1 s before his segment does; the linger would
        # carry it into the silent b-roll that follows.
        plan[1] = self.segment("Printed, cut and finished. Done now.", 1.6, 3.0,
                               spoken(("Printed,", 0.0, 0.4), ("cut", 0.45, 0.6),
                                      ("and", 0.6, 0.7), ("finished.", 0.72, 1.2),
                                      ("done", 2.4, 2.6), ("now.", 2.6, 2.9)))
        cues = voice_proof_props(plan)["captions"]
        self.assertIn("done now", [c["text"] for c in cues])
        for cue in cues:
            self.assertFalse(cue["from"] < 6.6 and cue["to"] > 4.6, cue)

    def test_captions_are_only_words_he_said(self):
        plan = self.plan()
        said = {"a", "sheet", "of", "plywood", "printed", "cut", "and", "finished", "15", "to",
                "rockler", "bottle", "foam", "roller"}
        for cue in voice_proof_props(plan)["captions"]:
            for word in cue["text"].lower().split():
                self.assertIn(word.strip(".,"), said)

    def test_captions_drop_trailing_punctuation(self):
        texts = [c["text"] for c in voice_proof_props(self.plan())["captions"]]
        self.assertFalse(any(t.endswith((".", ",")) for t in texts), texts)

    # --- key word -----------------------------------------------------------

    def test_each_line_after_the_hook_gets_its_key_word_bracket_when_said(self):
        keys = voice_proof_props(self.plan())["keyWords"]
        self.assertEqual([k["text"] for k in keys], ["15", "Rockler"])

    def test_the_key_word_enters_on_the_spoken_word_and_holds(self):
        keys = voice_proof_props(self.plan())["keyWords"]
        self.assertAlmostEqual(keys[0]["from"], 1.6 + 1.3, places=3)
        self.assertAlmostEqual(keys[0]["to"], 1.6 + 1.3 + KEY_WORD_SECONDS, places=3)

    def test_the_key_word_is_clamped_to_its_segment(self):
        plan = self.plan()
        keys = voice_proof_props(plan)["keyWords"]
        rockler = keys[1]
        self.assertLessEqual(rockler["to"], 6.6 + 2.5)

    def test_the_hook_line_has_no_key_word(self):
        keys = voice_proof_props(self.plan())["keyWords"]
        self.assertTrue(all(k["from"] >= 1.6 for k in keys))

    def test_the_key_word_is_left_out_of_the_captions(self):
        cues = voice_proof_props(self.plan())["captions"]
        words = [w for c in cues for w in c["text"].split()]
        self.assertNotIn("15", words)
        self.assertNotIn("Rockler", words)
        # The words around it are still captioned.
        self.assertIn("finished", words)
        self.assertIn("roller", words)

    def test_a_key_word_he_did_not_say_is_captioned_normally(self):
        plan = self.plan()
        plan[3] = self.segment("A Rockler bottle.", 6.6, 2.5,
                               spoken(("A", 0.0, 0.1), ("Rocklar", 0.1, 0.6), ("bottle.", 0.6, 1.0)))
        props = voice_proof_props(plan)
        self.assertEqual([k["text"] for k in props["keyWords"]], ["15"])
        self.assertIn("Rocklar", " ".join(c["text"] for c in props["captions"]))

    def test_no_full_line_is_shown_after_the_hook(self):
        plan = self.plan()
        props = voice_proof_props(plan)
        for seg in plan[1:]:
            if seg["text"]:
                bare = seg["text"].rstrip(".")
                for cue in props["captions"] + props["keyWords"]:
                    self.assertNotEqual(cue["text"], bare)

    # --- hook ---------------------------------------------------------------

    def test_the_hook_is_the_first_line(self):
        self.assertEqual(voice_proof_props(self.plan())["hook"], "A sheet of plywood.")

    # --- proof cards --------------------------------------------------------

    def test_a_card_cuts_in_before_the_word_it_proves(self):
        cards = voice_proof_props(self.plan())["cards"]
        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertEqual((card["number"], card["label"]), ("15", "per sheet"))
        self.assertAlmostEqual(card["from"], 1.6 + 1.3 - CARD_LEAD, places=3)
        self.assertAlmostEqual(CARD_LEAD, 0.6)
        self.assertAlmostEqual(card["to"], min(card["from"] + CARD_HOLD, 1.6 + 3.0), places=3)

    def test_a_card_whose_word_is_unsaid_starts_with_its_segment(self):
        plan = self.plan()
        plan[3]["card"] = {"text": "Rockler glue bottle"}
        card = voice_proof_props(plan)["cards"][1]
        self.assertAlmostEqual(card["from"], 6.6, places=3)
        self.assertAlmostEqual(card["to"], 6.6 + CARD_HOLD, places=3)

    def test_a_card_on_a_long_shot_holds_two_and_a_half_seconds(self):
        plan = self.plan()
        plan[3] = self.segment("A Rockler bottle. A foam roller.", 6.6, 5.0,
                               spoken(("A", 0.0, 0.1), ("Rockler", 0.1, 0.6)),
                               card={"text": "Glue, roller, sealer"})
        card = voice_proof_props(plan)["cards"][1]
        self.assertAlmostEqual(card["from"], 6.6, places=3)
        self.assertAlmostEqual(card["to"], 6.6 + CARD_HOLD, places=3)
        self.assertAlmostEqual(CARD_HOLD, 2.5)

    def test_the_lead_is_clamped_to_the_segment_start(self):
        plan = self.plan()
        plan[3]["card"] = {"number": "Rockler"}
        card = voice_proof_props(plan)["cards"][1]
        self.assertAlmostEqual(card["from"], 6.6, places=3)

    def test_no_card_field_means_no_card(self):
        plan = self.plan()
        del plan[1]["card"]
        self.assertEqual(voice_proof_props(plan)["cards"], [])

    def test_an_empty_or_unknown_card_draws_nothing(self):
        plan = self.plan()
        plan[1]["card"] = {"colour": "red", "text": "  "}
        self.assertEqual(voice_proof_props(plan)["cards"], [])


VOICE_STYLE = {"captions": {"mode": "voice"},
               "hookTitle": {"enabled": True, "hold": "first-beat", "minSeconds": 3}}


class TextDensity(Fixture, unittest.TestCase):
    """At most two text elements at once, by priority hook title > key word >
    proof card > caption; captions hidden while a key word shows."""

    def props(self, plan=None, style=VOICE_STYLE):
        return voice_proof_props(plan or self.plan(), style)

    def times(self, props, end=10.0):
        return [i / 30 for i in range(int(end * 30))]

    def test_never_more_than_two_texts_on_screen(self):
        props = self.props()
        self.assertEqual(max(text_count_at(props, t) for t in self.times(props)), 2)

    def test_no_caption_while_a_key_word_shows(self):
        props = self.props()
        for key in props["keyWords"]:
            for cue in props["captions"]:
                self.assertFalse(cue["from"] < key["to"] and key["from"] < cue["to"], (key, cue))

    def test_the_hook_title_has_at_most_one_companion(self):
        props = self.props()
        hook = props["hookWindow"]
        for t in self.times(props):
            if hook["from"] <= t < hook["to"]:
                self.assertLessEqual(text_count_at(props, t), 2, t)

    def test_the_hook_holds_to_the_first_cut_after_three_seconds(self):
        self.assertEqual(self.props()["hookWindow"], {"from": 0.0, "to": 4.6})

    def test_the_hook_can_hold_the_whole_reel(self):
        style = {**VOICE_STYLE, "hookTitle": {"enabled": True, "hold": "reel"}}
        self.assertEqual(self.props(style=style)["hookWindow"], {"from": 0.0, "to": 9.1})

    def test_no_hook_window_without_a_hook_title(self):
        self.assertNotIn("hookWindow", voice_proof_props(self.plan()))
        off = {**VOICE_STYLE, "hookTitle": {"enabled": False}}
        self.assertNotIn("hookWindow", self.props(style=off))

    def test_a_card_under_the_hook_waits_for_the_key_word_to_go(self):
        plan = self.plan()
        # "finished" is this line's key word (no digit in the script line).
        plan[1] = self.segment("Printed, cut and finished. Fifteen to a sheet.", 1.6, 3.0,
                               spoken(("Printed,", 0.0, 0.4), ("finished.", 0.72, 1.2),
                                      ("15", 1.3, 1.7)),
                               card={"number": "15", "label": "per sheet"})
        props = self.props(plan)
        key = props["keyWords"][0]
        card = props["cards"][0]
        self.assertAlmostEqual(card["from"], key["to"], places=3)
        self.assertAlmostEqual(card["to"], 4.6, places=3)
        self.assertGreaterEqual(card["to"] - card["from"], CARD_MIN_SECONDS)
        self.assertTrue(any("card" in line and "deferred" in line for line in props["log"]))

    def test_a_card_with_no_room_left_is_dropped_and_logged(self):
        plan = self.plan()
        # "15" is the key word here and sits under the hook to 4.0 s; the card
        # cannot fit before (2.3-2.9) or after (4.0-4.6) it.
        props = self.props(plan)
        self.assertEqual(props["cards"], [])
        self.assertTrue(any("dropped card" in line for line in props["log"]), props["log"])

    def test_captions_wait_out_the_hook_and_a_card_together(self):
        plan = self.plan()
        plan[1] = self.segment("And so it is, and so on.", 1.6, 3.0,
                               spoken(("And", 0.0, 0.2), ("so", 0.2, 0.4), ("it", 0.4, 0.5),
                                      ("is,", 0.5, 0.7), ("and", 1.7, 1.8), ("so", 1.8, 1.9),
                                      ("on.", 1.9, 2.2)),
                               card={"text": "Proof"})
        props = self.props(plan)
        card = props["cards"][0]
        hook = props["hookWindow"]
        for cue in props["captions"]:
            both = (max(card["from"], hook["from"]), min(card["to"], hook["to"]))
            self.assertFalse(cue["from"] < both[1] and both[0] < cue["to"], cue)

    def test_a_key_word_just_before_its_cut_is_dropped(self):
        plan = self.plan()
        # "Rockler" lands 0.2 s before the cut that ends its segment.
        plan[3] = self.segment("A Rockler bottle.", 6.6, 2.5,
                               spoken(("A", 0.0, 0.1), ("bottle.", 0.3, 0.8),
                                      ("Rockler", 2.3, 2.45)))
        props = self.props(plan)
        self.assertNotIn("Rockler", [k["text"] for k in props["keyWords"]])
        self.assertTrue(any("Rockler" in line for line in props["log"]))
        self.assertAlmostEqual(KEY_WORD_CUT_GUARD, 0.3)

    def test_a_key_word_clear_of_its_cut_stays(self):
        self.assertIn("Rockler", [k["text"] for k in self.props()["keyWords"]])


class SegmentsCarryTheirCard(unittest.TestCase):
    def test_a_card_rides_on_its_segment(self):
        out = render_segments([{"offset": 0, "duration": 4, "card": {"number": "15", "junk": 1}}])
        self.assertEqual(out[0]["card"], {"number": "15"})

    def test_no_card_keeps_the_segment_unchanged(self):
        out = render_segments([{"offset": 0, "duration": 4}])
        self.assertNotIn("card", out[0])


class VoiceMode(unittest.TestCase):
    def test_a_voice_style_on_a_voiced_plan(self):
        plan = {"style": {"captions": {"mode": "voice"}},
                "segments": [{"take": "A", "voiceover": {"audio": "x"}}]}
        self.assertTrue(voice_mode(plan))

    def test_kinetic_style_is_not(self):
        plan = {"style": {"captions": {"mode": "kinetic"}},
                "segments": [{"take": "A", "voiceover": {"audio": "x"}}]}
        self.assertFalse(voice_mode(plan))

    def test_an_unvoiced_plan_is_not(self):
        self.assertFalse(voice_mode({"style": {"captions": {"mode": "voice"}},
                                     "segments": [{"take": "A"}]}))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class AssembleAVoiceProofCut(unittest.TestCase):
    """assemble.py end to end with the voice style: what gets staged."""

    SLUG = "test-voice-proof-e2e"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.build = ROOT / "build" / self.SLUG
        self.stage = ROOT / "render" / "public" / "reels" / self.SLUG
        for path in (self.build, self.stage):
            shutil.rmtree(path, ignore_errors=True)

        def run(*args):
            subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args], check=True)

        for name in ("A", "B"):
            run("-f", "lavfi", "-i", "testsrc2=size=320x568:rate=30:duration=4",
                "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000:duration=4",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(d / f"{name}.mp4"))
        for n, seconds in {"1": 1.2, "2": 1.7}.items():
            run("-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}",
                "-af", "volume=-12dB", "-ac", "1", str(d / f"vo-{n}.wav"))
        (d / "vo-1.words.json").write_text(json.dumps({"words": spoken(
            ("A", 0.0, 0.1), ("sheet", 0.1, 0.4), ("of", 0.4, 0.5), ("plywood.", 0.5, 1.1))}))
        (d / "vo-2.words.json").write_text(json.dumps({"words": spoken(
            ("Printed,", 0.0, 0.4), ("cut", 0.45, 0.6), ("and", 0.6, 0.7), ("finished.", 0.72, 1.4))}))
        plan = {
            "version": 2, "slug": self.SLUG, "fps": 30, "pad": [0.07, 0.07],
            "loudness": {"i": -14, "tp": -1.5, "lra": 11}, "recipe_render": True,
            "style": {"id": "voice-proof", "captions": {"mode": "voice", "family": "archivo"}},
            "takes": {"A": {"path": str(d / "A.mp4")}, "B": {"path": str(d / "B.mp4")}},
            "segments": [
                {"take": "A", "start": 1.0, "end": 2.45, "kind": "structural", "reason": "shot",
                 "text": "A sheet of plywood.",
                 "voiceover": {"audio": str(d / "vo-1.wav"), "words": str(d / "vo-1.words.json"),
                               "duration": 1.45, "hold": 0.0}},
                {"take": "B", "start": 2.0, "end": 3.95, "kind": "structural", "reason": "shot",
                 "text": "Printed, cut and finished.", "card": {"number": "15", "label": "per sheet"},
                 "voiceover": {"audio": str(d / "vo-2.wav"), "words": str(d / "vo-2.words.json"),
                               "duration": 1.95, "hold": 0.0}},
            ],
        }
        self.plan_path = d / "cuts.json"
        self.plan_path.write_text(json.dumps(plan))

    def tearDown(self):
        for path in (self.build, self.stage):
            shutil.rmtree(path, ignore_errors=True)
        self.tmp.cleanup()

    def test_props_carry_voice_captions_key_word_hook_and_card(self):
        proc = subprocess.run(
            [sys.executable, "pipeline/assemble.py", str(self.plan_path), "--width", "320"],
            cwd=str(ROOT), capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        props = json.loads((self.stage / "props.json").read_text())
        self.assertEqual(props["hook"], "A sheet of plywood.")
        self.assertEqual([k["text"] for k in props["keyWords"]], ["finished"])
        self.assertTrue(props["captions"])
        self.assertTrue(all(len(c["text"].split()) <= 3 for c in props["captions"]))
        self.assertNotIn("finished", " ".join(c["text"] for c in props["captions"]))
        self.assertEqual(props["segments"][1]["card"], {"number": "15", "label": "per sheet"})
        self.assertEqual(len(props["cards"]), 1)
        # What the reel shows is what captions.json records.
        burned = json.loads((self.build / "captions.json").read_text())
        self.assertEqual(burned, props["captions"])
        self.assertIn("Printed, cut and finished.", (self.build / "captions.srt").read_text())


if __name__ == "__main__":
    unittest.main()
