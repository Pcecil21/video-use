"""Acceptance tests for the automix scorecard: each check must catch the defect it exists for.

The defects are the ones found by ear in real mashups on 2026-11-29 (vocal off the beat, overlapping lines,
out-of-key backing, drops no louder than verses, a beat grid with extra beats)."""
import unittest

import numpy as np

import automix_scorecard as sc

SR = 48000


def clicks(beat_s, seconds, shift_s=0.0, sr=SR):
    """A click on every beat, optionally late by shift_s."""
    x = np.zeros(int(seconds * sr))
    burst = np.hanning(96) * np.random.default_rng(0).standard_normal(96)
    t = shift_s
    while t < seconds - 0.01:
        i = int(round(t * sr))
        x[i:i + 96] += burst[: len(x) - i][:96]
        t += beat_s
    return x


def chord(freqs, seconds, sr=SR):
    t = np.arange(int(seconds * sr)) / sr
    return sum(np.sin(2 * np.pi * f * t) for f in freqs) / len(freqs)


class GridLockTests(unittest.TestCase):
    def test_on_grid_audio_reads_as_locked(self):
        r = sc.grid_lock(clicks(0.5, 16), SR, beat_s=0.5, start_s=0, end_s=16)
        self.assertLessEqual(abs(r["best_shift_ms"]), 6)

    def test_late_audio_is_measured_late(self):
        r = sc.grid_lock(clicks(0.5, 16, shift_s=0.060), SR, beat_s=0.5, start_s=0, end_s=16)
        self.assertAlmostEqual(r["best_shift_ms"], 60, delta=8)


class BeatGridTests(unittest.TestCase):
    def test_regular_grid_has_no_outliers(self):
        self.assertEqual(sc.beat_outliers(np.arange(0, 60, 0.6)), [])

    def test_extra_and_missing_beats_are_reported(self):
        beats = list(np.arange(0, 30, 0.6))
        beats.insert(10, beats[10] - 0.3)          # an extra beat, like the tracker produced on a sparse intro
        del beats[30]                              # and a missing one
        out = sc.beat_outliers(np.array(beats))
        self.assertGreaterEqual(len(out), 2)

    def test_half_bars_are_counted(self):
        # downbeats every 4 beats, except one run of seven 2-beat "bars" (a 14-beat turnaround)
        idx = [0, 4, 8, 12] + [14, 16, 18, 20, 22, 24, 26] + [30, 34, 38]
        beats = np.arange(40) * 0.6
        runs = sc.odd_bar_runs(beats, beats[idx])
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["beats"], 14)
        self.assertAlmostEqual(runs[0]["start_s"], 7.2, places=3)
        self.assertAlmostEqual(runs[0]["end_s"], 15.6, places=3)


class KeyTests(unittest.TestCase):
    C_MAJOR = [0, 2, 4, 5, 7, 9, 11]

    def test_in_key_chord_scores_high(self):
        x = chord([261.63, 329.63, 392.00], 6)     # C E G
        self.assertGreater(sc.key_share(x, SR, self.C_MAJOR), 0.8)

    def test_out_of_key_chord_scores_low(self):
        x = chord([277.18, 369.99, 415.30], 6)     # C# F# G#
        self.assertLess(sc.key_share(x, SR, self.C_MAJOR), 0.4)


class PhraseTests(unittest.TestCase):
    def test_overlapping_phrases_are_found(self):
        placed = [{"bar": 68, "start_s": 123.3, "end_s": 130.8}, {"bar": 72, "start_s": 129.6, "end_s": 137.1}]
        self.assertEqual(sc.phrase_overlaps(placed, tolerance_s=0.5), [{"bars": [68, 72], "overlap_s": 1.2}])

    def test_small_tail_overlap_is_allowed(self):
        placed = [{"bar": 52, "start_s": 94.3, "end_s": 100.8}, {"bar": 56, "start_s": 100.5, "end_s": 104.9}]
        self.assertEqual(sc.phrase_overlaps(placed, tolerance_s=0.5), [])


class ContrastTests(unittest.TestCase):
    def test_drop_contrast_is_drop_level_minus_verse_level(self):
        x = np.concatenate([0.05 * np.ones(SR * 4), 0.2 * np.ones(SR * 4)])
        sections = [{"name": "v", "kind": "verse", "start_s": 0, "end_s": 4}, {"name": "d", "kind": "drop", "start_s": 4, "end_s": 8}]
        self.assertAlmostEqual(sc.drop_contrast_db(x, SR, sections), 12.04, places=1)


class VerdictTests(unittest.TestCase):
    def test_one_failed_gate_fails_the_card_and_names_it(self):
        checks = [sc.check("true peak", -1.8, "<=", -1.0), sc.check("drop contrast", 1.0, ">=", 3.0)]
        card = sc.verdict(checks)
        self.assertFalse(card["passed"])
        self.assertEqual(card["failed"], ["drop contrast"])

    def test_warnings_do_not_fail_the_card(self):
        card = sc.verdict([sc.check("grid drift", 55, "<=", 40, gate=False)])
        self.assertTrue(card["passed"])
        self.assertEqual(card["warnings"], ["grid drift"])


if __name__ == "__main__":
    unittest.main()
