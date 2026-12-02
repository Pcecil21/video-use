"""Focused checks for the timing and fallback contract."""

import unittest
from types import SimpleNamespace

from dj_blend import compatibility, graph, make_plan, phrase_phase


def track(bpm, key="A minor", *, grid=0.95):
    beats = [i * 60 / bpm for i in range(160)]
    downbeats = beats[::4]
    return dict(path="fixture.wav", bpm=bpm, duration=160 * 60 / bpm,
                bpm_confidence=0.95, key=key, key_confidence=0.8, meter=4,
                grid_confidence=grid, beats=beats, downbeats=downbeats,
                bar_novelty=[0.82 if i and i % 8 == 0 else 0.03 for i in range(len(downbeats))])


def options(**overrides):
    values = dict(bpm1=None, bpm2=None, phrase1=None, phrase2=None, meter=None, max_change=12)
    return SimpleNamespace(**(values | overrides))


class BlendTests(unittest.TestCase):
    def test_automatic_blend_spans_eight_bars_and_maps_every_quarter_note(self):
        plan = make_plan(track(120), track(125), options())
        self.assertEqual(plan["source_overlap_bars"], 8)
        self.assertEqual(plan["overlap_samples"], 16 * 48000)
        self.assertEqual(len(plan["map"]), 33)
        self.assertEqual(plan["map"][-1], [737280, 768000])
        self.assertAlmostEqual(plan["track1"]["start"], 48)
        self.assertEqual(plan["track2"]["start"], 0)
        self.assertEqual(plan["pitch_shift_semitones"], 0)

    def test_weak_downbeats_require_an_explicit_phrase_anchor(self):
        uncertain = track(120, grid=0.36)
        with self.assertRaisesRegex(ValueError, "downbeats or meter are uncertain"):
            graph(uncertain, None, None, None, outgoing=True)
        phrase = graph(uncertain, 120, 0.0, 4, outgoing=True)
        self.assertEqual(phrase["end"] - phrase["start"], 16)

    def test_half_time_mismatch_stops_the_blend(self):
        with self.assertRaisesRegex(ValueError, "half/double time"):
            make_plan(track(124), track(62), options())

    def test_even_novelty_does_not_infer_a_phrase_start(self):
        with self.assertRaisesRegex(ValueError, "clear repeating"):
            phrase_phase([0.35] * 32)

    def test_phrase_recurrence_is_compared_to_ordinary_bar_variation(self):
        scores = [0.04] * 40
        for index, score in [(8, 0.127), (16, 0.137), (32, 0.174), (22, 0.09)]:
            scores[index] = score
        self.assertEqual(phrase_phase(scores)[0], 0)

    def test_key_clashes_are_flagged_without_correction(self):
        self.assertIn("clash", compatibility(track(120), track(125, "F# major")))
        self.assertIn("Relative", compatibility(track(120), track(125, "C major")))


if __name__ == "__main__":
    unittest.main()
