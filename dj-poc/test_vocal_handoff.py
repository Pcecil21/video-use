import unittest

import numpy as np

from vocal_handoff import choose_handoff


class VocalHandoffTests(unittest.TestCase):
    def choose(self, outgoing, incoming, **kwargs):
        return choose_handoff(outgoing, incoming, boundary=1000, first=700, last=1400, rate=1000, **kwargs)

    def test_quiet_phrase_boundary_does_not_move(self):
        vocal = np.ones((2000, 2), dtype=np.float32) * 0.2
        vocal[900:1100] = 0
        point, report = self.choose(vocal, vocal)
        self.assertEqual(point, 1000)
        self.assertEqual(report["status"], "quiet_at_boundary")

    def test_later_gap_takes_priority_when_outgoing_voice_spans_boundary(self):
        outgoing = np.ones((2000, 2), dtype=np.float32) * 0.2
        outgoing[700:900] = 0
        outgoing[1120:1300] = 0
        incoming = np.zeros_like(outgoing)
        point, report = self.choose(outgoing, incoming)
        self.assertEqual(point, 1210)
        self.assertEqual(report["status"], "low_energy_handoff")
        self.assertLess(report["chosen_vocal_dbfs"][0], report["boundary_vocal_dbfs"][0])

    def test_active_incoming_requires_review_even_when_outgoing_is_quiet(self):
        outgoing = np.zeros((2000, 2), dtype=np.float32)
        incoming = np.ones_like(outgoing) * 0.2
        point, report = self.choose(outgoing, incoming)
        self.assertEqual(point, 1000)
        self.assertTrue(report["review_recommended"])
        self.assertEqual(report["status"], "fallback_no_shared_low_energy_interval")

    def test_manual_point_is_sample_exact_and_reviewed_on_active_vocals(self):
        outgoing = np.ones((2000, 2), dtype=np.float32) * 0.2
        outgoing[900:1020] = 0
        incoming = np.zeros_like(outgoing)
        point, report = self.choose(outgoing, incoming, at=1063)
        self.assertEqual(point, 1063)
        self.assertEqual(report["status"], "manual_override")
        self.assertTrue(report["review_recommended"])
        with self.assertRaisesRegex(ValueError, "outside the allowed sample range"):
            self.choose(outgoing, incoming, at=1401)


if __name__ == "__main__":
    unittest.main()
