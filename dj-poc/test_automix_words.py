"""Tests for word-aware placement: transcripts become lines, lines can be pinned, and the sheet shows the words."""
import unittest

import automix_draft as ad
import automix_words as aw

SCRIBE = {"words": [
    {"type": "word", "text": "Bring", "start": 43.1, "end": 43.5}, {"type": "spacing", "text": " ", "start": 43.5, "end": 43.6},
    {"type": "word", "text": "me", "start": 43.6, "end": 43.8}, {"type": "word", "text": "a", "start": 43.9, "end": 44.0},
    {"type": "word", "text": "higher", "start": 44.1, "end": 45.0}, {"type": "word", "text": "love.", "start": 45.1, "end": 46.2},
    {"type": "word", "text": "Worlds", "start": 63.5, "end": 64.0}, {"type": "word", "text": "are", "start": 64.1, "end": 64.3},
    {"type": "word", "text": "turning,", "start": 64.4, "end": 65.4},
    {"type": "word", "text": "we're", "start": 66.6, "end": 66.9}, {"type": "word", "text": "hanging", "start": 67.0, "end": 67.6},
    {"type": "word", "text": "on.", "start": 67.7, "end": 68.7}]}


class SentenceTests(unittest.TestCase):
    def test_lines_end_at_punctuation_and_at_long_pauses(self):
        lines = aw.sentences(SCRIBE)
        self.assertEqual([l["text"] for l in lines], ["Bring me a higher love.", "Worlds are turning,", "we're hanging on."])
        self.assertEqual((lines[0]["start"], lines[0]["end"]), (43.1, 46.2))

    def test_words_inside_a_span(self):
        lines = aw.sentences(SCRIBE)
        self.assertEqual(aw.text_for(lines, 43.0, 46.5), "Bring me a higher love.")
        self.assertEqual(aw.text_for(lines, 63.0, 69.0), "Worlds are turning, we're hanging on.")
        self.assertEqual(aw.text_for(lines, 50.0, 55.0), "")

    def test_gaps_to_the_neighbouring_words(self):
        before, after = aw.neighbours(aw.sentences(SCRIBE), 63.5, 65.4)
        self.assertAlmostEqual(before, 17.3, places=1)
        self.assertAlmostEqual(after, 1.2, places=1)


class PinTests(unittest.TestCase):
    """Pins are how a producer's choice of words is given to draft."""

    def test_a_pin_can_end_at_a_bar_instead_of_starting_on_one(self):
        # "Look inside your heart, I'll look inside mine" must END as the drop at bar 32 lands.
        pin = ad.parse_pins("17.06-21.78<32")[0]
        s = ad.resolve_pins([pin], bar_s=1.936, beat_s=0.484)[0]
        end = s["at_bar"] * 1.936 + s["offset_beats"] * 0.484 + (21.78 - 17.06)
        self.assertAlmostEqual(32 * 1.936 - end, 0.5, places=2)
        self.assertNotIn("ends_before_bar", s)

    def test_a_pin_can_be_distant(self):
        pin = ad.parse_pins("0.66-5.44@0.5~")[0]
        self.assertTrue(pin["distant"])
        self.assertEqual((pin["at_bar"], pin["offset_beats"]), (0, 2.0))

    def test_pinned_cuts_take_their_lead_in_and_tail_from_the_words_around_them(self):
        lines = aw.sentences(SCRIBE)
        s = ad.resolve_pins(ad.parse_pins("63.5-65.4@10"), 2.0, 0.5, lines=lines)[0]
        self.assertEqual(s["pad_before_s"], 0.35)             # 17 s of space before it
        self.assertEqual(s["pad_after_s"], 1.05)              # next words 1.2 s later: stop 0.15 s short of them


class SheetTests(unittest.TestCase):
    def test_sheet_shows_the_words_that_were_placed_and_every_line_available(self):
        spec = {"name": "demo", "bpm": 120.0, "sections": [{"name": "intro", "kind": "intro", "bars": [0, 8]}],
                "vocal": {"slots": [{"at_bar": 4, "start": 43.1, "end": 46.2, "offset_beats": 0.0}]}}
        sheet = aw.lyric_sheet(spec, {"vox": aw.sentences(SCRIBE)})
        self.assertIn("| 0:08.0 | 4 | vox | Bring me a higher love. |", sheet)
        self.assertIn("- 63.50-65.40  Worlds are turning,", sheet)


class ConsoleTests(unittest.TestCase):
    def test_printing_a_file_name_outside_the_windows_code_page_does_not_crash(self):
        # Bug: `automix.py words` died with UnicodeEncodeError after transcribing a file named
        # "Any Given Sunday ｜ Locker Room Speech" because the Windows console encoding (cp1252) has no "｜".
        import io
        import automix
        out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        automix.safe_console(out)
        print("Any Given Sunday ｜ Locker Room Speech.mp3: 78 lines", file=out)
        out.flush()
        self.assertIn(b"Any Given Sunday ? Locker Room Speech", out.buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
