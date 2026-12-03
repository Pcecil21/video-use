"""Acceptance tests for artifact-specific listening feedback (DJ Lab Phase 2 feedback slice / Phase 8 rules).

What these protect, in Pete's terms:
  - a pairing he rejected is remembered and not drafted again by accident;
  - a structural complaint ("sounds like two songs", "drop too weak") is never answered by nudging a mix level;
  - a placeholder like "your note here" never counts as his opinion;
  - approving one version does not approve its descendants;
  - nothing turns a comment into a star rating.
"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

import automix_ratings as ratings
import feedback as fb
import recordings as rec


def tone(path, hz, seconds=0.5, sr=22050):
    t = np.arange(int(seconds * sr)) / sr
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, 0.2 * np.sin(2 * np.pi * hz * t), sr, subtype="PCM_16")
    return Path(path)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "library.sqlite3"
        lib = self.tmp / "Music"
        self.vocal = tone(lib / "Vocal Song.wav", 220)
        self.bed = tone(lib / "Bed Song.wav", 330)
        self.drop = tone(lib / "Drop Song.wav", 440)
        rec.scan(self.db, lib)                                   # library files are originals

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def render(self, name, hz, sources, parent=None, run_id=None, job="Job-01"):
        out = tone(self.tmp / "Archive" / job / name, hz)
        return fb.register_render(self.db, out, job=job, run_id=run_id, sources=sources, parent=parent)


class PairingMemory(Base):
    def test_a_rejected_pairing_is_found_again_in_a_new_combination(self):
        a = self.render("v1.wav", 500, [("vocal", self.vocal), ("bed", self.bed)])
        fb.add(self.db, a, who="Pete", wording="It still sounds like two separate songs.", wording_kind="verbatim",
               status="rejected", source="test", categories=["cohesion"], categories_by="agent")
        ids = [rec.file_sha256(p) for p in (self.vocal, self.bed, self.drop)]
        hits = fb.rejected_pairings(self.db, ids)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["artifact"], a)
        self.assertIn("two separate songs", hits[0]["wording"])

    def test_an_unrelated_combination_is_not_flagged(self):
        a = self.render("v1.wav", 500, [("vocal", self.vocal), ("bed", self.bed)])
        fb.add(self.db, a, who="Pete", wording="no", wording_kind="verbatim", status="rejected", source="test")
        ids = [rec.file_sha256(p) for p in (self.vocal, self.drop)]
        self.assertEqual(fb.rejected_pairings(self.db, ids), [])

    def test_a_later_verdict_on_the_same_render_replaces_the_rejection(self):
        a = self.render("v1.wav", 500, [("vocal", self.vocal), ("bed", self.bed)])
        fb.add(self.db, a, who="Pete", wording="no", wording_kind="verbatim", status="rejected", source="test")
        fb.add(self.db, a, who="Pete", wording="actually fine", wording_kind="verbatim", status="approved", source="test")
        ids = [rec.file_sha256(p) for p in (self.vocal, self.bed)]
        self.assertEqual(fb.rejected_pairings(self.db, ids), [])

    def test_a_later_improved_render_of_the_same_pairing_clears_it(self):
        # Al Green x The xx: v1 "two separate recordings" (rejected); v2 "sits together" after a timing rebuild.
        v1 = self.render("v1.wav", 500, [("vocal", self.vocal), ("bed", self.bed)])
        fb.add(self.db, v1, who="Pete", wording="two separate recordings", wording_kind="verbatim", status="rejected", source="t1")
        v2 = self.render("v2.wav", 510, [("vocal", self.vocal), ("bed", self.bed)], parent=v1)
        fb.add(self.db, v2, who="Pete", wording="sits together", wording_kind="verbatim", status="partially_improved", source="t2")
        self.assertEqual(fb.rejected_pairings(self.db, [rec.file_sha256(self.vocal), rec.file_sha256(self.bed)]), [])

    def test_a_comment_without_a_verdict_does_not_clear_a_rejection(self):
        v1 = self.render("v1.wav", 500, [("vocal", self.vocal), ("bed", self.bed)])
        fb.add(self.db, v1, who="Pete", wording="no", wording_kind="verbatim", status="rejected", source="t1")
        v2 = self.render("v2.wav", 510, [("vocal", self.vocal), ("bed", self.bed)])
        fb.add(self.db, v2, who="Pete", wording="hmm", wording_kind="verbatim", status="no_verdict", source="t2")
        self.assertEqual(len(fb.rejected_pairings(self.db, [rec.file_sha256(self.vocal), rec.file_sha256(self.bed)])), 1)

    def test_the_gate_blocks_without_a_stated_change_and_passes_with_one(self):
        a = self.render("v1.wav", 500, [("vocal", self.vocal), ("bed", self.bed)])
        fb.add(self.db, a, who="Pete", wording="no", wording_kind="verbatim", status="rejected", source="test")
        paths = [self.vocal, self.bed, self.drop]
        self.assertFalse(fb.pairing_gate(self.db, paths)["ok"])
        self.assertTrue(fb.pairing_gate(self.db, paths, revisit="vocal now over the bed's own chorus progression")["ok"])

    def test_unknown_sources_do_not_block_and_are_reported(self):
        stray = tone(self.tmp / "elsewhere" / "Unregistered.wav", 700)
        g = fb.pairing_gate(self.db, [stray, self.bed])
        self.assertTrue(g["ok"])
        self.assertEqual(g["unregistered"], [str(stray)])


class StructuralFeedbackStopsNumericTuning(Base):
    def make_log(self):
        log = self.tmp / "Job-01" / "ratings.jsonl"
        spec = {"bpm": 120, "mix": {"hall_db": -11.0}, "tunables": {"mix.hall_db": [-17.0, -5.0]}, "sources": {}}
        ratings.record_run(log, spec, True, run_id="run_a")
        ratings.rate(log, "run_a", 4, "good")
        return log

    def test_a_structural_complaint_blocks_the_run_as_a_base_for_next(self):
        log = self.make_log()
        a = self.render("runs/run_a/mix.wav", 500, [("vocal", self.vocal)], run_id="run_a")
        fb.add(self.db, a, who="Pete", wording="the beat drop still isn't strong enough", wording_kind="verbatim",
               status="partially_improved", source="test", categories=["drop_impact"], categories_by="agent")
        blocked = fb.blocked_runs(self.db, ratings.history(log))
        self.assertIn("run_a", blocked)
        self.assertIsNone(ratings.next_variant(log, blocked=blocked))

    def test_a_mix_level_complaint_still_allows_numeric_tuning(self):
        log = self.make_log()
        a = self.render("runs/run_a/mix.wav", 500, [("vocal", self.vocal)], run_id="run_a")
        fb.add(self.db, a, who="Pete", wording="vocal a little buried", wording_kind="verbatim",
               status="partially_improved", source="test", categories=["vocal_clarity"], categories_by="agent")
        blocked = fb.blocked_runs(self.db, ratings.history(log))
        self.assertEqual(blocked, {})
        self.assertIsNotNone(ratings.next_variant(log, blocked=blocked))


class RatingsAreNeverInvented(Base):
    def test_a_comment_with_a_number_in_it_does_not_become_a_rating(self):
        a = self.render("v1.wav", 500, [("vocal", self.vocal)])
        fb.add(self.db, a, who="Pete", wording="4/5 vibe but drums cheap", wording_kind="verbatim", status="no_verdict", source="test")
        self.assertIsNone(fb.latest(self.db, a)["rating"])

    def test_placeholder_rating_is_ignored_by_the_ratings_log(self):
        log = self.tmp / "J" / "ratings.jsonl"
        spec = {"bpm": 120, "mix": {"hall_db": -11.0}, "tunables": {"mix.hall_db": [-17.0, -5.0]}, "sources": {}}
        ratings.record_run(log, spec, True, run_id="r1")
        ratings.rate(log, "r1", 4, "your note here")
        self.assertIsNone(ratings.history(log)["r1"]["score"])
        self.assertIsNone(ratings.next_variant(log))            # nothing genuinely rated, nothing to build on

    def test_placeholder_rating_is_imported_but_excluded(self):
        job = self.tmp / "Archive" / "Trio"
        log = job / "automix" / "ratings.jsonl"
        spec = {"bpm": 120, "sources": {"vox": {"file": str(self.vocal)}}}
        ratings.record_run(log, spec, True, run_id="f5")
        with open(log, "a", encoding="utf-8") as f:              # the exact line the real Trio log holds
            f.write(json.dumps({"type": "rating", "id": "f5", "score": 4, "note": "your note here"}) + "\n")
        tone(job / "automix" / "runs" / "f5" / "mix.wav", 510)
        n = fb.import_ratings_log(self.db, log)
        self.assertEqual(n, 1)
        row = fb.latest(self.db, rec.file_sha256(job / "automix" / "runs" / "f5" / "mix.wav"))
        self.assertEqual(row["rating"], 4)
        self.assertEqual(row["rating_excluded"], "placeholder note")


class RateReachesTheCatalog(Base):
    """Regression (2026-12-02): `automix.py rate` wrote only ratings.jsonl, so Pete's Draft-Trio-01 score never
    reached the catalog feedback table that pairing_gate / blocked_runs / calibration read."""

    def job(self):
        job = self.tmp / "Archive" / "Draft-01"
        log = job / "ratings.jsonl"
        ratings.record_run(log, {"bpm": 120, "sources": {"vox": {"file": str(self.vocal)}}}, True, run_id="r1")
        mix = tone(job / "runs" / "r1" / "mix.wav", 510)
        return log, rec.file_sha256(mix)

    def test_rate_with_a_catalog_writes_one_feedback_row(self):
        log, art = self.job()
        ratings.rate(log, "r1", 3, "vocal lands late", db=self.db)
        row = fb.latest(self.db, art)
        self.assertEqual(row["rating"], 3)
        self.assertEqual(row["wording"], "vocal lands late")
        self.assertEqual(row["status"], "no_verdict")            # a score alone is not approved/rejected

    def test_rating_again_does_not_duplicate_earlier_rows(self):
        log, art = self.job()
        ratings.rate(log, "r1", 3, "first", db=self.db)
        ratings.rate(log, "r1", 4, "second", db=self.db)
        import sqlite3
        with sqlite3.connect(self.db) as c:
            n = c.execute("SELECT COUNT(*) FROM feedback WHERE artifact=?", (art,)).fetchone()[0]
        self.assertEqual(n, 2)
        self.assertEqual(fb.latest(self.db, art)["rating"], 4)

    def test_rate_without_a_catalog_only_writes_the_log(self):
        log, art = self.job()
        ratings.rate(log, "r1", 3, "log only")
        self.assertEqual(ratings.history(log)["r1"]["score"], 3)
        self.assertEqual(fb.latest(self.db, art)["status"], "unreviewed")

    def test_the_rate_command_writes_to_the_catalog(self):
        import os
        import subprocess
        import sys
        log, art = self.job()
        env = dict(os.environ, DJ_LIBRARY_DB=str(self.db))     # never the real catalog
        out = subprocess.run([sys.executable, str(Path(__file__).with_name("automix.py")), "rate", str(log.parent),
                              "r1", "2", "chords clash"], env=env, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("catalog: 1 new feedback row", out.stdout)
        self.assertEqual(fb.latest(self.db, art)["rating"], 2)

    def test_a_score_after_an_approval_keeps_the_approved_baseline(self):
        # PR #5 review: baseline() read only the newest row, so a no_verdict score revoked an approval.
        log, art = self.job()
        fb.register_run(self.db, log.parent / "runs" / "r1", spec={"sources": {}})
        fb.add(self.db, art, who="Pete", wording="sounds good", wording_kind="verbatim", status="approved", source="t")
        ratings.rate(log, "r1", 5, "great", db=self.db)
        base = fb.baseline(self.db)
        self.assertIsNotNone(base)
        self.assertEqual(base["artifact"], art)

    def test_a_missing_run_folder_is_reported_not_silent(self):
        log, _ = self.job()
        shutil.rmtree(log.parent / "runs")
        with self.assertRaises(FileNotFoundError):
            ratings.rate(log, "r1", 3, "no audio", db=self.db)
        self.assertEqual(ratings.history(log)["r1"]["score"], 3)  # the log line is still kept


class ApprovalStaysWithTheArtifact(Base):
    def test_approval_of_a_parent_is_not_inherited_by_its_revision(self):
        parent = self.render("v1.wav", 500, [("vocal", self.vocal), ("bed", self.bed)])
        fb.add(self.db, parent, who="Pete", wording="that's the one", wording_kind="verbatim", status="approved", source="test")
        child = self.render("v2.wav", 510, [("vocal", self.vocal), ("bed", self.bed)], parent=parent)
        base = fb.baseline(self.db, job="Job-01")
        self.assertEqual(base["artifact"], parent)
        self.assertEqual(fb.latest(self.db, child)["status"], "unreviewed")

    def test_no_baseline_when_nothing_is_approved(self):
        a = self.render("v1.wav", 500, [("vocal", self.vocal)])
        fb.add(self.db, a, who="Pete", wording="better", wording_kind="verbatim", status="partially_improved", source="test")
        self.assertIsNone(fb.baseline(self.db, job="Job-01"))

    def test_invalid_status_and_category_are_refused(self):
        a = self.render("v1.wav", 500, [("vocal", self.vocal)])
        with self.assertRaises(ValueError):
            fb.add(self.db, a, who="Pete", wording="x", wording_kind="verbatim", status="loved", source="test")
        with self.assertRaises(ValueError):
            fb.add(self.db, a, who="Pete", wording="x", wording_kind="verbatim", status="rejected", source="test", categories=["vibes"])


class RunRegistration(Base):
    def test_registering_a_child_does_not_relabel_its_parents_job(self):
        # Bug found on the real import 2026-12-01: Nine Ball Unified-06 was relabelled as Drop-07, its child.
        parent = self.render("one-song.wav", 500, [("vocal", self.vocal)], job="Unified-06")
        child_audio = tone(self.tmp / "Archive" / "Drop-07" / "stronger.wav", 510)
        manifest = self.tmp / "m.json"
        manifest.write_text(json.dumps({"entries": [{"audio": str(child_audio), "job": "Drop-07",
                                                     "parent": str(self.tmp / "Archive" / "Unified-06" / "one-song.wav")}]}))
        fb.import_manifest(self.db, manifest)
        with fb.closing(fb.connect(self.db)) as c:
            self.assertEqual(c.execute("SELECT job FROM renders WHERE artifact=?", (parent,)).fetchone()[0], "Unified-06")

    def test_register_run_links_the_run_audio_to_its_original_songs(self):
        stem = tone(self.tmp / "Archive" / "Job-01" / "draft" / "vocal_vocals.wav", 225)
        run = self.tmp / "Archive" / "Job-01" / "runs" / "abc123"
        mix = tone(run / "mix.wav", 600)
        spec = {"sources": {"vox": {"file": str(stem)}, "bed": {"file": str(self.bed)}},
                "notes": {"drafted_from": {"vocal": str(self.vocal), "bed": str(self.bed)}}}
        (run / "spec.json").write_text(json.dumps(spec))
        (run / "provenance.json").write_text(json.dumps({"id": "abc123", "parent": None, "outputs": {"mix.wav": rec.file_sha256(mix)}}))
        art = fb.register_run(self.db, run)
        self.assertEqual(art, rec.file_sha256(mix))
        roles = fb.sources_of(self.db, art)
        self.assertEqual({r["recording"] for r in roles}, {rec.file_sha256(self.vocal), rec.file_sha256(self.bed)})


class ReviewFollowUps(Base):
    """PR #1 review findings on the feedback gates."""

    def test_a_rejection_involving_a_song_scanned_later_is_remembered(self):
        new = tone(self.tmp / "Incoming" / "New Song.wav", 880)
        rec.resolve(self.db, str(new))                                 # seen by a draft, not yet scanned
        a = self.render("v1.wav", 500, [("vocal", new), ("bed", self.bed)])
        fb.add(self.db, a, who="Pete", wording="no", wording_kind="verbatim", status="rejected", source="t")
        rec.scan(self.db, new.parent)                                  # the library scan classifies it afterwards
        self.assertEqual(len(fb.rejected_pairings(self.db, [rec.file_sha256(new), rec.file_sha256(self.bed)])), 1)

    def test_a_later_comment_without_a_verdict_does_not_unblock_a_run(self):
        a = self.render("runs/r1/mix.wav", 500, [("vocal", self.vocal)], run_id="r1")
        fb.add(self.db, a, who="Pete", wording="two songs", wording_kind="verbatim", status="rejected", source="t1")
        fb.add(self.db, a, who="Pete", wording="hmm", wording_kind="verbatim", status="no_verdict", source="t2")
        self.assertIn("r1", fb.blocked_runs(self.db, ["r1"]))

    def test_a_structural_complaint_stays_until_a_later_verdict_clears_it(self):
        a = self.render("runs/r2/mix.wav", 500, [("vocal", self.vocal)], run_id="r2")
        fb.add(self.db, a, who="Pete", wording="drop weak", wording_kind="verbatim", status="partially_improved",
               source="t1", categories=["drop_impact"], categories_by="agent")
        fb.add(self.db, a, who="Pete", wording="nice", wording_kind="verbatim", status="no_verdict", source="t2")
        self.assertIn("r2", fb.blocked_runs(self.db, ["r2"]))
        fb.add(self.db, a, who="Pete", wording="that's it", wording_kind="verbatim", status="approved", source="t3")
        self.assertNotIn("r2", fb.blocked_runs(self.db, ["r2"]))


if __name__ == "__main__":
    unittest.main()
