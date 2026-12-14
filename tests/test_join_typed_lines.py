"""Join integrity checks speech, and a typed b-roll line is not speech.

Whisper hallucinates on footage with no one talking -- "レ", "yardım" -- and the
join check diffed those against the plan as dropped and doubled words, on a
recipe render whose every segment was a typed line over process footage. A
segment carrying `text` shows that line instead of what was said over it
(assemble.build_captions), so its span is left out of the diff on both sides.
A cut with no typed segments is checked exactly as before.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from verify import outside_typed_lines  # noqa: E402

RESOLVED = {"segments": [
    {"offset": 0.0, "duration": 4.0, "text": "A Rockler bottle."},
    {"offset": 4.0, "duration": 3.0},
    {"offset": 7.0, "duration": 2.5, "text": "Made to order."},
]}


class OutsideTypedLines(unittest.TestCase):
    def test_words_over_a_typed_line_are_dropped(self):
        heard = [{"word": "レ", "start": 1.2}, {"word": "hello", "start": 4.5},
                 {"word": "yardım", "start": 8.1}]

        kept = outside_typed_lines(heard, RESOLVED, "start")

        self.assertEqual([w["word"] for w in kept], ["hello"])

    def test_a_cut_with_no_typed_lines_keeps_every_word(self):
        plain = {"segments": [{"offset": 0.0, "duration": 9.5}]}
        heard = [{"word": "a", "start": 1.0}, {"word": "b", "start": 8.0}]

        self.assertEqual(outside_typed_lines(heard, plain, "start"), heard)


if __name__ == "__main__":
    unittest.main()
