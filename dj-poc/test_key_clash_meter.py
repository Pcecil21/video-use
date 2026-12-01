import json
import tempfile
from pathlib import Path
import unittest

from key_clash_meter import CAMELOT_POSITIONS, camelot_distance, camelot_position, is_compatible, read_report, transpose_key


class KeyClashMeterTests(unittest.TestCase):
    def read(self, **changes):
        report = {
            "sources": ["vocal.wav", "backing.wav"],
            "overlap_keys": {
                "outgoing_vocal": {"key": "D major", "key_confidence": 0.8},
                "incoming_instrumental": {"key": "G major", "key_confidence": 0.7},
            },
            "plan": {"tempo_ratio_track2": 1.25, "pitch_shift_semitones": 0},
            "render": {"pitch_shift_semitones": 0},
        }
        report.update(changes)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            path.write_text(json.dumps(report), encoding="utf-8")
            return read_report(path)

    def test_canonical_positions_aliases_and_basic_compatibility(self):
        self.assertEqual(len(set(CAMELOT_POSITIONS)), 24)
        self.assertEqual(camelot_position("D major"), "10B")
        self.assertEqual(camelot_position("G♭ major"), "2B")
        self.assertEqual(camelot_position("Eb minor"), "2A")
        self.assertEqual(transpose_key("D♭ minor", -2), "B minor")
        self.assertTrue(is_compatible("12A", "1A"))
        self.assertTrue(is_compatible("8A", "8B"))
        self.assertFalse(is_compatible("12A", "1B"))
        self.assertEqual(camelot_distance("12A", "6B"), 7)

    def test_tempo_ratio_does_not_change_key_when_pitch_is_preserved(self):
        result = self.read()
        self.assertEqual(result.instrumental, result.instrumental_detected)
        self.assertEqual(result.instrumental.position, "9B")
        self.assertEqual(result.distance, 1)
        self.assertTrue(result.compatible)

    def test_reported_pitch_shift_changes_only_the_effective_backing(self):
        result = self.read(plan={"pitch_shift_semitones": 7}, render={"pitch_shift_semitones": 7})
        self.assertEqual(result.instrumental_detected.key, "G major")
        self.assertEqual(result.instrumental.key, "D major")
        self.assertEqual(result.instrumental.position, result.vocal.position)
        self.assertEqual(result.distance, 0)

    def test_incompatible_positions_flag_a_potential_clash(self):
        result = self.read(plan={"pitch_shift_semitones": 1}, render={"pitch_shift_semitones": 1})
        self.assertFalse(result.compatible)
        self.assertIn("Potential key clash.", result.messages)

    def test_unknown_fractional_and_conflicting_offsets_withhold_effective_key(self):
        for plan, render, reason in (
            ({"tempo_ratio_track2": 1.25}, {}, "unspecified"),
            ({"pitch_shift_semitones": 0.5}, {"pitch_shift_semitones": 0.5}, "Fractional"),
            ({"pitch_shift_semitones": 1}, {"pitch_shift_semitones": 2}, "disagree"),
        ):
            with self.subTest(reason=reason):
                result = self.read(plan=plan, render=render)
                self.assertEqual(result.instrumental_detected.position, "9B")
                self.assertIsNone(result.instrumental.position)
                self.assertIsNone(result.compatible)
                self.assertTrue(any(reason in message for message in result.messages))

    def test_unresolved_overlap_retains_low_confidence_without_full_track_fallback(self):
        result = self.read(
            tracks=[{"source": {"key": "A major"}}, {"source": {"key": "A major"}}],
            overlap_keys={
                "outgoing_vocal": {"key": "D major", "key_confidence": 0.59},
                "incoming_instrumental": {"key": None, "key_confidence": 0.15},
            },
        )
        self.assertEqual(result.vocal.position, "10B")
        self.assertIsNone(result.instrumental.key)
        self.assertEqual(result.low_confidence, ("instrumental",))
        self.assertIsNone(result.compatible)


if __name__ == "__main__":
    unittest.main()
