"""Tests for the local listening scorer wrapper. The model itself is replaced by a stand-in, so these run fast
and check only what this project adds: scoring in short pieces (the real model ran out of memory on a 3-minute
file when given it whole) and a duration-weighted average."""
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

import automix_listen as al


class FakePredictor:
    """Scores each requested span by its start time, so the test can see exactly which spans were asked for."""

    def __init__(self):
        self.calls = []

    def forward(self, batch):
        self.calls.append([(m["start_time"], m["end_time"]) for m in batch])
        return [{"PQ": 5.0 + m["start_time"] / 100, "PC": 6.0, "CE": 7.0, "CU": 8.0} for m in batch]


class AestheticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "a.wav"
        sf.write(self.path, np.zeros((16000 * 70, 2)), 16000)       # 70 seconds

    def tearDown(self):
        self.tmp.cleanup()

    def test_long_file_is_scored_one_piece_at_a_time(self):
        fake = FakePredictor()
        al.aesthetics(self.path, piece_s=30, predictor=fake)
        self.assertEqual(fake.calls, [[(0, 30)], [(30, 60)], [(60, 70)]])   # never the whole file in one call

    def test_average_is_weighted_by_piece_length(self):
        r = al.aesthetics(self.path, piece_s=30, predictor=FakePredictor())
        # pieces score PQ 5.0, 5.3, 5.6 with weights 30, 30, 10
        self.assertAlmostEqual(r["PQ"], (5.0 * 30 + 5.3 * 30 + 5.6 * 10) / 70, places=6)
        self.assertEqual([p["start_s"] for p in r["pieces"]], [0, 30, 60])
        self.assertAlmostEqual(r["CU"], 8.0)

    def test_a_trailing_sliver_is_folded_into_the_previous_piece(self):
        sf.write(self.path, np.zeros((16000 * 62, 2)), 16000)       # 62 s: a 2 s last piece would be noise
        fake = FakePredictor()
        al.aesthetics(self.path, piece_s=30, predictor=fake)
        self.assertEqual(fake.calls, [[(0, 30)], [(30, 62)]])


class PinnedWeightsTests(unittest.TestCase):
    """The scorer's weights are pinned by hash, so a changed or tampered download is refused."""

    def test_matching_file_is_accepted_and_any_other_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "model.safetensors"
            f.write_bytes(b"known weights")
            import hashlib
            good = hashlib.sha256(b"known weights").hexdigest()
            al.verify_sha256(f, good)                      # no error
            f.write_bytes(b"known weights, tampered")
            with self.assertRaises(RuntimeError):
                al.verify_sha256(f, good)

    def test_the_pin_names_one_exact_revision_and_hash(self):
        self.assertRegex(al.MODEL_REVISION, r"^[0-9a-f]{40}$")
        self.assertRegex(al.MODEL_SHA256, r"^[0-9a-f]{64}$")


class AgreementTests(unittest.TestCase):
    def test_counts_pairs_where_the_scorer_prefers_what_pete_preferred(self):
        scores = {"v1": {"PQ": 6.4, "CE": 5.6}, "v2": {"PQ": 7.0, "CE": 6.6}, "v3": {"PQ": 7.7, "CE": 6.8}, "v4": {"PQ": 6.7, "CE": 6.4}}
        pairs = [("v2", "v1"), ("v4", "v3")]                         # (preferred, rejected)
        out = al.agreement(scores, pairs)
        self.assertEqual(out["PQ"], {"agree": 1, "of": 2, "misses": [["v4", "v3"]]})
        self.assertEqual(out["CE"]["agree"], 1)


if __name__ == "__main__":
    unittest.main()
