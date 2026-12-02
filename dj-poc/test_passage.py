"""Acceptance tests for passage checks (DJ Lab Phase 3a timing, 3b phrases).

The regression cases are real failures, kept as timings only (no lyrics) in fixtures/passage_regressions.json:
  - The xx "Intro": its beat grid is broken for the first ~37 s. Al Green v1 was warped onto it and Pete heard
    "two separate recordings". The check must call that span unreliable and the rest reliable.
  - We Coming: the renders Pete called "cut awkwardly" (3b5fc233f3) and "not natural" (b1da477e07), and the
    next revision (fa585fc96a), cut through sung lines. The word-placed render he rated 4/5 (68d6179d87) did not.
  - We Coming: a Deion "closing line" slot held 2.6 s of speech and then 8 s of nothing.
"""
import json
import unittest
from pathlib import Path

import numpy as np

import automix_words as aw
import passage as ps

FIX = json.loads((Path(__file__).parent / "fixtures" / "passage_regressions.json").read_text())


def grid(bpm, seconds, start=0.0, per_bar=4):
    beats = list(np.arange(start, seconds, 60.0 / bpm))
    return beats, beats[::per_bar]


class Timing(unittest.TestCase):
    def test_the_xx_intro_opening_is_unreliable_and_its_body_is_reliable(self):
        b, d = FIX["xx_intro"]["beats"], FIX["xx_intro"]["downbeats"]
        head = ps.timing(b, d, 0.0, 37.0)
        body = ps.timing(b, d, 40.0, 120.0)
        self.assertFalse(head["reliable"])
        self.assertTrue(any("irregular" in r for r in head["reasons"]), head["reasons"])
        self.assertTrue(body["reliable"], body["reasons"])
        self.assertAlmostEqual(body["bpm"], 100.0, delta=0.5)

    def test_nine_balls_opening_is_flagged(self):
        t = ps.timing(FIX["nine_ball"]["beats"], FIX["nine_ball"]["downbeats"], 0.0, 37.0)
        self.assertFalse(t["reliable"])

    def test_a_steady_grid_is_reliable_and_a_half_time_target_picks_the_half_reading(self):
        b, d = grid(120, 60)
        t = ps.timing(b, d, 5, 55, target_bpm=60)
        self.assertTrue(t["reliable"], t["reasons"])
        self.assertAlmostEqual(t["drift_pct"], 0.0, delta=0.2)
        self.assertEqual(t["reading"]["name"], "half")
        self.assertAlmostEqual(t["reading"]["stretch_pct"], 0.0, delta=0.2)

    def test_tempo_drift_is_reported(self):
        # 120 -> 126 BPM across 60 s: each interval a little shorter than the last
        ibis = np.linspace(0.5, 60 / 126, 124)
        b = list(np.concatenate([[0.0], np.cumsum(ibis)]))
        t = ps.timing(b, b[::4], 0, b[-1])
        self.assertGreater(abs(t["drift_pct"]), 4.0)
        self.assertTrue(any("drift" in w for w in t["warnings"]), t["warnings"])

    def test_meter_comes_from_the_downbeats_and_mixed_bars_are_unreliable(self):
        b, _ = grid(120, 60)
        t3 = ps.timing(b, b[::3], 1, 59)
        self.assertEqual(t3["meter"]["beats_per_bar"], 3)
        mixed = sorted(set(b[::3][:10] + b[::4][8:]))
        t = ps.timing(b, mixed, 1, 59)
        self.assertFalse(t["reliable"])
        self.assertTrue(any("meter" in r for r in t["reasons"]), t["reasons"])

    def test_too_few_beats_is_unreliable_not_a_guess(self):
        b, d = grid(120, 60)
        t = ps.timing(b, d, 10.0, 11.0)
        self.assertFalse(t["reliable"])
        self.assertIsNone(t["bpm"])


class Phrases(unittest.TestCase):
    def setUp(self):
        self.lines = aw.sentences({"words": FIX["higher_love_words"]})

    def test_the_renders_pete_called_awkward_cut_through_lines_and_the_word_placed_one_does_not(self):
        # Each slot is judged by the cut it really makes, pads included, and must keep its last line's tail.
        for rid, expect_flag in (("3b5fc233f3", True), ("b1da477e07", True), ("fa585fc96a", True), ("68d6179d87", False)):
            rows = ps.check_slots(self.lines, FIX["we_coming_slots"][rid]["vocal"])
            issues = [i for r in rows for i in r["issues"]]
            self.assertEqual(bool(issues), expect_flag, (rid, issues))

    def test_completing_a_cut_takes_whole_lines_and_a_tail_up_to_the_next_words(self):
        line = self.lines[10]
        nxt = self.lines[11]
        got = ps.complete(self.lines, line["start"] + 0.5, line["end"] - 0.5)
        self.assertEqual(got["start"], line["start"])
        self.assertGreater(got["end"], line["end"])
        self.assertLessEqual(got["end"], nxt["start"])
        self.assertEqual(ps.check_cut(self.lines, got["start"], got["end"])["issues"], [])

    def test_a_speech_slot_that_runs_on_past_its_words_is_dead_air(self):
        words = FIX["deion_words"]
        closing = ps.dead_air(words, 32.64, 43.37)
        self.assertTrue(closing)
        self.assertGreater(closing[0]["seconds"], 7.0)
        self.assertEqual(ps.dead_air(words, 32.64, 35.8), [])

    def test_without_words_a_cut_is_unverified_rather_than_trusted(self):
        r = ps.check_cut(None, 10.0, 14.0)
        self.assertEqual(r["status"], "unverified")
        self.assertIn("silence", r["reason"])


class SpecCheck(unittest.TestCase):
    """check_spec judges each slot against the transcript of the voice it actually plays."""

    def test_a_slot_naming_another_speaker_is_judged_by_that_speakers_words(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            tr = d / "words" / "transcripts"
            tr.mkdir(parents=True)
            say = lambda s, e: {"type": "word", "text": "x.", "start": s, "end": e}   # noqa: E731
            (tr / "one.json").write_text(json.dumps({"words": [say(1.0, 2.0), say(10.0, 11.0)]}))
            (tr / "two.json").write_text(json.dumps({"words": [say(5.0, 6.0)]}))
            spec = {"out_dir": str(d), "sources": {"speech": {"file": "one.wav"}, "speech2": {"file": "two.wav"}},
                    "speech": {"source": "speech", "slots": [
                        {"at_bar": 0, "start": 1.0, "end": 2.0},
                        {"at_bar": 8, "start": 5.0, "end": 6.0, "source": "speech2"}]}}
            (d / "spec.json").write_text(json.dumps(spec))
            r = ps.check_spec(d / "spec.json", beats_for=lambda f: ([], [], ""))
            self.assertEqual(r["problems"], 0, ps.format_report(r))


class Pickups(unittest.TestCase):
    def test_a_line_starting_half_a_beat_early_is_a_pickup_into_the_next_downbeat(self):
        downbeats = [0.0, 2.0, 4.0, 6.0]
        p = ps.pickup(3.75, downbeats, beat_s=0.5)
        self.assertEqual(p["downbeat"], 4.0)
        self.assertAlmostEqual(p["pickup_beats"], 0.5)

    def test_a_line_on_the_downbeat_has_no_pickup(self):
        p = ps.pickup(4.0, [0.0, 2.0, 4.0, 6.0], beat_s=0.5)
        self.assertEqual((p["downbeat"], p["pickup_beats"]), (4.0, 0.0))

    def test_a_line_starting_late_in_a_bar_is_measured_against_that_bars_downbeat(self):
        p = ps.pickup(5.0, [0.0, 2.0, 4.0, 6.0], beat_s=0.5)       # 2 beats after 4.0, 2 beats before 6.0
        self.assertEqual(p["downbeat"], 6.0)
        self.assertAlmostEqual(p["pickup_beats"], 2.0)


class TranscriptConfidence(unittest.TestCase):
    def test_faster_whisper_probabilities_and_scribe_logprobs_both_read_as_0_to_1(self):
        fw = {"words": [{"type": "word", "probability": 0.9}, {"type": "word", "probability": 0.5}]}
        sc = {"words": [{"type": "word", "logprob": np.log(0.8)}, {"type": "spacing", "logprob": -9.0}]}
        self.assertAlmostEqual(ps.transcript_confidence(fw), 0.7)
        self.assertAlmostEqual(ps.transcript_confidence(sc), 0.8, places=5)
        self.assertIsNone(ps.transcript_confidence({"words": []}))


class LocalTranscription(unittest.TestCase):
    def test_faster_whisper_segments_become_a_transcript_the_line_finder_reads(self):
        import fw_transcribe
        def W(w, s, e, p):
            return type("W", (), {"word": w, "start": s, "end": e, "probability": p})
        segs = [type("S", (), {"words": [W(" Look", 1.0, 1.3, 0.9), W(" inside.", 1.35, 1.9, 0.8)]}),
                type("S", (), {"words": [W(" Higher", 4.0, 4.4, 0.7)]})]
        out = fw_transcribe.to_transcript(segs, duration=10.0, language="en", model="medium", source="x.wav")
        self.assertEqual(out["audio_duration_secs"], 10.0)
        self.assertEqual([w["text"] for w in out["words"]], ["Look", "inside.", "Higher"])
        self.assertEqual([ln["text"] for ln in aw.sentences(out)], ["Look inside.", "Higher"])
        self.assertIn("local", out["engine"])


if __name__ == "__main__":
    unittest.main()
