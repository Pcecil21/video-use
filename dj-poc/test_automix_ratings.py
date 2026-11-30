"""Acceptance tests for the ratings log and the next-variant proposer (the "auto-improve" loop).

The loop's contract: Pete's rating is the only judge of taste; code only does the bookkeeping. The next render
starts from the best-rated spec that passed its scorecard and changes exactly one declared tunable."""
import json
import tempfile
import unittest
from pathlib import Path

import automix_ratings as ar

BASE = {
    "name": "demo", "out_dir": "ignored", "bpm": 120,
    "mix": {"hall_db": -11.0, "vocal_over_bed_db": 5.0},
    "tunables": {"mix.hall_db": [-17.0, -5.0], "mix.vocal_over_bed_db": [1.0, 9.0]},
}


def copy(spec):
    return json.loads(json.dumps(spec))


class IdTests(unittest.TestCase):
    def test_id_ignores_name_and_paths_but_not_settings(self):
        other = copy(BASE); other["name"] = "renamed"; other["out_dir"] = "elsewhere"
        self.assertEqual(ar.spec_id(BASE), ar.spec_id(other))
        other["mix"]["hall_db"] = -8.0
        self.assertNotEqual(ar.spec_id(BASE), ar.spec_id(other))


class LogTests(unittest.TestCase):
    def test_rating_round_trips_and_latest_rating_wins(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "ratings.jsonl"
            ar.record_run(log, BASE, passed=True)
            ar.rate(log, ar.spec_id(BASE), 2, "vocal too far away")
            ar.rate(log, ar.spec_id(BASE), 4, "better on speakers")
            h = ar.history(log)
            self.assertEqual(h[ar.spec_id(BASE)]["score"], 4)
            self.assertEqual(h[ar.spec_id(BASE)]["notes"], ["vocal too far away", "better on speakers"])

    def test_rating_an_unknown_render_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(KeyError):
                ar.rate(Path(d) / "ratings.jsonl", "nope", 3, "")

    def test_score_must_be_1_to_5(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "ratings.jsonl"
            ar.record_run(log, BASE, passed=True)
            with self.assertRaises(ValueError):
                ar.rate(log, ar.spec_id(BASE), 7, "")


class NextVariantTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.log = Path(self.dir.name) / "ratings.jsonl"

    def tearDown(self):
        self.dir.cleanup()

    def run_and_rate(self, spec, score, passed=True):
        ar.record_run(self.log, spec, passed=passed)
        if score is not None:
            ar.rate(self.log, ar.spec_id(spec), score, "")

    def test_changes_exactly_one_tunable_within_its_range(self):
        self.run_and_rate(BASE, 3)
        nxt, change = ar.next_variant(self.log)
        diffs = [k for k in ("hall_db", "vocal_over_bed_db") if nxt["mix"][k] != BASE["mix"][k]]
        self.assertEqual(len(diffs), 1)
        lo, hi = BASE["tunables"]["mix." + diffs[0]]
        self.assertTrue(lo <= nxt["mix"][diffs[0]] <= hi)
        self.assertEqual(change["param"], "mix." + diffs[0])

    def test_starts_from_the_best_rated_passing_render(self):
        self.run_and_rate(BASE, 2)
        better = copy(BASE); better["mix"]["hall_db"] = -8.0
        self.run_and_rate(better, 5)
        failed = copy(BASE); failed["mix"]["hall_db"] = -5.0
        self.run_and_rate(failed, 5, passed=False)          # a 5 on a render that failed its checks is not a base
        nxt, change = ar.next_variant(self.log)
        self.assertEqual(change["base"], ar.spec_id(better))

    def test_never_proposes_a_spec_already_rendered(self):
        self.run_and_rate(BASE, 3)
        seen = {ar.spec_id(BASE)}
        for _ in range(8):
            out = ar.next_variant(self.log)
            if out is None:
                break
            nxt, _ = out
            self.assertNotIn(ar.spec_id(nxt), seen)
            seen.add(ar.spec_id(nxt))
            self.run_and_rate(nxt, 3)

    def test_moves_further_in_the_direction_that_was_rated_higher(self):
        self.run_and_rate(BASE, 3)
        wetter = copy(BASE); wetter["mix"]["hall_db"] = -8.0
        self.run_and_rate(wetter, 4)                        # Pete preferred more hall
        nxt, change = ar.next_variant(self.log)
        self.assertEqual(change["param"], "mix.hall_db")
        self.assertGreater(nxt["mix"]["hall_db"], -8.0)

    def test_nothing_rated_means_nothing_to_propose(self):
        ar.record_run(self.log, BASE, passed=True)
        self.assertIsNone(ar.next_variant(self.log))


if __name__ == "__main__":
    unittest.main()
