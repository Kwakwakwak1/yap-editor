"""A voiceover render: Kris's recorded line drives each shot.

The contract (VOICEOVER-CONTRACT.md, Render): each voiced segment lasts as long
as his take plus a short tail; his take is the main audio with the clip's own
sound ducked under it; the hook shows its line as kinetic text, and every other
segment shows only its one key word, timed to when he says it -- or nothing,
when the word is not found in what he said. Full-line narration text after the
hook is what made the old renders read as machine-made.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

from assemble import (  # noqa: E402
    VOICEOVER_DUCK_DB,
    bed_gain_db,
    build_captions,
    extract_voiceover_segment,
    is_voiceover_plan,
    key_word_index,
    voiceover_captions,
)
from common import measure_loudness, media_duration  # noqa: E402

CASES = json.loads((ROOT / "render" / "src" / "layers" / "key-word-cases.json").read_text())["cases"]


class KeyWordIndexMatchesTheRenderer(unittest.TestCase):
    def test_every_shared_case(self):
        for case in CASES:
            with self.subTest(words=case["words"]):
                self.assertEqual(key_word_index(case["words"]), case["index"])


def spoken(*words):
    """A words file's entries: (text, start, end) on the take's own clock."""
    return [{"word": w, "start": s, "end": e} for w, s, e in words]


class VoiceoverCaptions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def words_file(self, name, words):
        path = self.dir / name
        path.write_text(json.dumps({"words": words}))
        return str(path)

    def segment(self, text, offset, duration, words, name=None):
        seg = {"take": "A", "start": 0.0, "end": duration, "text": text,
               "offset": offset, "duration": duration}
        if words is not None:
            seg["voiceover"] = {"audio": "unused.wav",
                                "words": self.words_file(name or f"w{offset}.json", words),
                                "duration": duration}
        return seg

    def plan(self):
        return [
            self.segment("A sheet of plywood.", 0.0, 1.6,
                         spoken(("A", 0.0, 0.1), ("sheet", 0.1, 0.4), ("of", 0.4, 0.5),
                                ("plywood.", 0.5, 1.2))),
            self.segment("Printed, cut and finished. Fifteen to a sheet.", 1.6, 3.0,
                         spoken(("Printed,", 0.0, 0.4), ("cut", 0.45, 0.6), ("and", 0.6, 0.7),
                                ("finished.", 0.72, 1.2), ("Fifteen", 1.3, 1.7),
                                ("to", 1.7, 1.8), ("a", 1.8, 1.85), ("sheet.", 1.85, 2.3))),
            self.segment("A Rockler bottle. A foam roller.", 4.6, 2.5,
                         spoken(("A", 0.0, 0.1), ("Rocklar", 0.1, 0.6), ("bottle.", 0.6, 1.0),
                                ("A", 1.1, 1.2), ("foam", 1.2, 1.5), ("roller.", 1.5, 2.0))),
        ]

    def test_the_hook_shows_its_whole_line(self):
        burned, _spoken = voiceover_captions(self.plan())
        hook = [c for c in burned if c["from"] < 1.6]
        self.assertEqual(len(hook), 1)
        self.assertEqual(hook[0]["text"], "A sheet of plywood.")

    def test_the_hook_line_is_timed_to_his_words_when_they_match(self):
        burned, _spoken = voiceover_captions(self.plan())
        hook = burned[0]
        self.assertEqual([w["from"] for w in hook["words"]], [0.0, 0.1, 0.4, 0.5])

    def test_after_the_hook_each_segment_shows_only_its_key_word_when_said(self):
        burned, _spoken = voiceover_captions(self.plan())
        second = [c for c in burned if 1.6 <= c["from"] < 4.6]
        self.assertEqual(len(second), 1)
        self.assertEqual(second[0]["text"], "finished")
        self.assertEqual(len(second[0]["words"]), 1)
        # His "finished." starts 0.72 s into his take, which starts at 1.6.
        self.assertAlmostEqual(second[0]["from"], 1.6 + 0.72, places=3)
        self.assertAlmostEqual(second[0]["words"][0]["from"], 1.6 + 0.72, places=3)
        # Held to the end of the segment, not cut off when he stops saying it.
        self.assertAlmostEqual(second[0]["to"], 1.6 + 3.0 - 0.05, places=3)

    def test_a_key_word_he_did_not_say_shows_no_text(self):
        # The line's key word is "Rockler"; whisper heard "Rocklar".
        burned, _spoken = voiceover_captions(self.plan())
        self.assertEqual([c for c in burned if c["from"] >= 4.6], [])

    def test_no_cue_after_the_hook_carries_more_than_one_word(self):
        burned, _spoken = voiceover_captions(self.plan())
        for cue in burned[1:]:
            self.assertEqual(len(cue["text"].split()), 1, cue)

    def test_a_line_with_no_qualifying_word_shows_no_text(self):
        plan = self.plan()
        plan[1] = self.segment("And that is it.", 1.6, 3.0,
                               spoken(("And", 0.0, 0.2), ("that", 0.2, 0.4),
                                      ("is", 0.4, 0.5), ("it.", 0.5, 0.8)))
        burned, _spoken = voiceover_captions(plan)
        self.assertEqual([c for c in burned if 1.6 <= c["from"] < 4.6], [])

    def test_a_segment_after_the_hook_with_no_take_shows_no_text(self):
        plan = self.plan()
        plan[1] = self.segment("Printed, cut and finished.", 1.6, 3.0, None)
        burned, _spoken = voiceover_captions(plan)
        self.assertEqual([c for c in burned if 1.6 <= c["from"] < 4.6], [])

    def test_the_hook_falls_back_to_reading_time_when_his_words_differ(self):
        plan = self.plan()
        plan[0] = self.segment("A sheet of plywood.", 0.0, 1.6,
                               spoken(("Sheet", 0.2, 0.5), ("of", 0.5, 0.6), ("ply", 0.6, 0.8)))
        burned, _spoken = voiceover_captions(plan)
        self.assertEqual(burned[0]["text"], "A sheet of plywood.")
        self.assertEqual(len(burned[0]["words"]), 4)

    def test_the_spoken_captions_carry_everything_he_said_for_the_srt(self):
        _burned, spoken_cues = voiceover_captions(self.plan())
        said = " ".join(c["text"] for c in spoken_cues)
        self.assertIn("Fifteen", said)
        self.assertIn("Rocklar", said)
        rocklar = next(c for c in spoken_cues if "Rocklar" in c["text"])
        self.assertGreaterEqual(rocklar["from"], 4.6)

    def test_the_repeated_key_word_is_timed_to_the_same_occurrence(self):
        plan = self.plan()
        plan[1] = self.segment("Sheet after sheet after sheet.", 1.6, 3.0,
                               spoken(("Sheet", 0.0, 0.3), ("after", 0.3, 0.5),
                                      ("sheet", 0.5, 0.8), ("after", 0.8, 1.0),
                                      ("sheet.", 1.0, 1.4)))
        burned, _spoken = voiceover_captions(plan)
        cue = next(c for c in burned if 1.6 <= c["from"] < 4.6)
        # key_word_index picks the first "Sheet" (earliest of equal length).
        self.assertEqual(cue["text"], "Sheet")
        self.assertAlmostEqual(cue["from"], 1.6, places=3)


class VoiceoverPlansAreRecognised(unittest.TestCase):
    def test_a_plan_with_a_voiced_segment_is_one(self):
        self.assertTrue(is_voiceover_plan({"segments": [{"take": "A"}, {"take": "B", "voiceover": {"audio": "x"}}]}))

    def test_a_recipe_plan_without_takes_is_not(self):
        self.assertFalse(is_voiceover_plan({"recipe_render": True, "segments": [{"take": "A", "text": "x"}]}))


class NonVoiceoverCaptionsUnchanged(unittest.TestCase):
    """A typed recipe render with no voiceover keeps its full typed lines."""

    def test_typed_lines_still_type_out_in_full(self):
        plan = {"takes": {"A": {"path": "x.mov"}}}
        segs = [{"take": "A", "start": 0.0, "end": 2.0, "text": "One two three four.",
                 "offset": 0.0, "duration": 2.0, "padded_start": 0.0},
                {"take": "A", "start": 2.0, "end": 4.0, "text": "Five six seven eight.",
                 "offset": 2.0, "duration": 2.0, "padded_start": 2.0}]
        cues, _skipped, _refused = build_captions(plan, segs, 6, 3.0)
        self.assertEqual([c["text"] for c in cues], ["One two three four.", "Five six seven eight."])


class BedGain(unittest.TestCase):
    def test_the_bed_sits_the_duck_below_the_voice(self):
        self.assertAlmostEqual(bed_gain_db(-20.0, -25.0), -20.0 - VOICEOVER_DUCK_DB + 25.0)
        self.assertEqual(VOICEOVER_DUCK_DB, 18.0)

    def test_a_quiet_bed_is_never_lifted(self):
        self.assertEqual(bed_gain_db(-20.0, -50.0), 0.0)

    def test_a_silent_bed_is_dropped(self):
        self.assertIsNone(bed_gain_db(-20.0, float("-inf")))
        self.assertIsNone(bed_gain_db(-20.0, -70.0))

    def test_an_unmeasurable_voice_keeps_a_fixed_duck(self):
        self.assertEqual(bed_gain_db(float("nan"), -20.0), -VOICEOVER_DUCK_DB)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class ExtractVoiceoverSegment(unittest.TestCase):
    """Real ffmpeg on generated media: the segment is his take's length, and his
    take is what you hear."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        # A 3 s clip with a loud 1 kHz bed, and a 1.5 s quieter 440 Hz "voice".
        self.clip = self.dir / "clip.mp4"
        subprocess.run([
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=size=320x568:rate=30:duration=3",
            "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000:duration=3",
            "-af", "volume=-6dB", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(self.clip)], check=True)
        self.voice = self.dir / "voice.wav"
        subprocess.run([
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1.5",
            "-af", "volume=-20dB", "-ac", "1", str(self.voice)], check=True)

    def tearDown(self):
        self.tmp.cleanup()

    def extract(self, start, end, hold, duration):
        out = self.dir / "seg.mp4"
        extract_voiceover_segment(
            source=self.clip, start=start, end=end, hold=hold, voice=self.voice,
            duration=duration, out=out, work_dir=self.dir, video_filter="scale=320:-2,fps=30,format=yuv420p",
            encoder="libx264")
        return out

    def test_the_segment_lasts_as_long_as_asked(self):
        out = self.extract(0.5, 2.25, 0.0, 1.75)
        self.assertAlmostEqual(media_duration(out), 1.75, delta=0.05)

    def test_a_clip_shorter_than_the_take_holds_its_last_frame(self):
        out = self.extract(0.0, 2.9, 1.1, 4.0)
        self.assertAlmostEqual(media_duration(out), 4.0, delta=0.05)
        video = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
             "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(out)],
            capture_output=True, text=True, check=True).stdout.strip()
        self.assertAlmostEqual(int(video), 120, delta=2)

    def test_his_voice_is_on_top_and_the_bed_is_ducked(self):
        out = self.extract(0.5, 2.25, 0.0, 1.75)
        # Split the mix back into its tones: the voice (440 Hz) must be the
        # louder by about the duck.
        def level(freq):
            proc = subprocess.run(
                ["ffmpeg", "-hide_banner", "-i", str(out), "-af",
                 f"bandpass=f={freq}:width_type=q:w=8,volumedetect", "-t", "1.4", "-f", "null", "-"],
                capture_output=True, text=True)
            line = next(l for l in proc.stderr.splitlines() if "mean_volume" in l)
            return float(line.split("mean_volume:")[1].split("dB")[0])
        voice, bed = level(440), level(1000)
        self.assertGreater(voice - bed, VOICEOVER_DUCK_DB - 4)
        self.assertLess(voice - bed, VOICEOVER_DUCK_DB + 4)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class AssembleAVoiceoverCut(unittest.TestCase):
    """assemble.py end to end on a two-segment voiceover plan."""

    SLUG = "test-voiceover-e2e"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.build = ROOT / "build" / self.SLUG
        shutil.rmtree(self.build, ignore_errors=True)

        def run(*args):
            subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args], check=True)

        for name in ("A", "B"):
            run("-f", "lavfi", "-i", "testsrc2=size=320x568:rate=30:duration=4",
                "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000:duration=4",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(d / f"{name}.mp4"))
        durations = {"1": 1.2, "2": 1.7}
        for n, seconds in durations.items():
            run("-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}",
                "-af", "volume=-12dB", "-ac", "1", str(d / f"vo-{n}.wav"))
        (d / "vo-1.words.json").write_text(json.dumps({"words": spoken(
            ("A", 0.0, 0.1), ("sheet", 0.1, 0.4), ("of", 0.4, 0.5), ("plywood.", 0.5, 1.1))}))
        (d / "vo-2.words.json").write_text(json.dumps({"words": spoken(
            ("Printed,", 0.0, 0.4), ("cut", 0.45, 0.6), ("and", 0.6, 0.7), ("finished.", 0.72, 1.4))}))
        self.durations = {k: v + 0.25 for k, v in durations.items()}
        plan = {
            "version": 1, "slug": self.SLUG, "fps": 30, "pad": [0.07, 0.07],
            "loudness": {"i": -14, "tp": -1.5, "lra": 11}, "recipe_render": True,
            "takes": {"A": {"path": str(d / "A.mp4")}, "B": {"path": str(d / "B.mp4")}},
            "segments": [
                {"take": "A", "start": 1.0, "end": 1.0 + self.durations["1"], "kind": "structural", "reason": "shot",
                 "text": "A sheet of plywood.",
                 "voiceover": {"audio": str(d / "vo-1.wav"), "words": str(d / "vo-1.words.json"),
                               "duration": self.durations["1"], "hold": 0.0}},
                {"take": "B", "start": 2.5, "end": 3.9, "kind": "structural", "reason": "shot",
                 "text": "Printed, cut and finished.",
                 "voiceover": {"audio": str(d / "vo-2.wav"), "words": str(d / "vo-2.words.json"),
                               "duration": self.durations["2"], "hold": 0.55}},
            ],
        }
        self.plan_path = d / "cuts.json"
        self.plan_path.write_text(json.dumps(plan))

    def tearDown(self):
        shutil.rmtree(self.build, ignore_errors=True)
        self.tmp.cleanup()

    def assemble(self):
        proc = subprocess.run(
            [sys.executable, "pipeline/assemble.py", str(self.plan_path), "--width", "320", "--no-stage"],
            cwd=str(ROOT), capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        return proc.stdout

    def test_each_segment_lasts_his_take_plus_the_tail(self):
        self.assemble()
        resolved = json.loads((self.build / "cuts.resolved.json").read_text())
        for seg, key in zip(resolved["segments"], ("1", "2")):
            self.assertAlmostEqual(seg["duration"], self.durations[key], delta=0.07)

    def test_the_reel_shows_the_hook_then_only_the_key_word(self):
        self.assemble()
        cues = json.loads((self.build / "captions.json").read_text())
        self.assertEqual(cues[0]["text"], "A sheet of plywood.")
        self.assertEqual([c["text"] for c in cues[1:]], ["finished"])
        offset = json.loads((self.build / "cuts.resolved.json").read_text())["segments"][1]["offset"]
        self.assertAlmostEqual(cues[1]["from"], offset + 0.72, places=2)

    def test_the_srt_carries_his_whole_lines(self):
        self.assemble()
        srt = (self.build / "captions.srt").read_text()
        self.assertIn("Printed, cut and finished.", srt)


if __name__ == "__main__":
    unittest.main()
