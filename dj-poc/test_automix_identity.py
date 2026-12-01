"""Acceptance tests for reproducibility: caches follow content, and a render is identified by everything that
produced it. Each test names the real failure it guards against."""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

import automix
import automix_draft as ad
import automix_ratings as ar
from test_automix_draft import clicks
# analyze() and separate() record into the music catalog; these module hooks point it at a throwaway file so a
# test run never writes the real catalog.
from test_automix_draft import setUpModule, tearDownModule  # noqa: F401
from test_automix_render import BEAT, SR, click_track, tone_bursts


def same_size_variant(src, dst, seed):
    """A different recording with exactly the same file size and name: the case name/size keys got wrong."""
    x, sr = sf.read(src, dtype="float32", always_2d=True)
    x = x + np.random.default_rng(seed).normal(0, 1e-3, x.shape).astype("float32")
    sf.write(dst, x, sr, subtype="FLOAT")
    assert Path(dst).stat().st_size == Path(src).stat().st_size


class AnalysisCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.work = self.tmp / "work"; self.work.mkdir()
        self.song = self.tmp / "a" / "song.wav"; self.song.parent.mkdir()
        x = clicks(120, 40, first_s=0.0)
        sf.write(self.song, np.stack([x, x], 1), 22050, subtype="FLOAT")
        self.calls = []

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def tracker(self, path):
        self.calls.append(Path(path))
        beats = np.arange(0, 39.9, 0.5)
        return beats.tolist(), beats[::4].tolist()

    def test_unchanged_source_reuses_its_analysis(self):
        a = ad.analyze(self.song, self.work, tracker=self.tracker)
        b = ad.analyze(self.song, self.work, tracker=self.tracker)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(a, b)
        self.assertEqual(a["source_sha256"], automix.recordings.file_sha256(self.song))

    def test_a_different_recording_with_the_same_name_and_size_is_analysed_afresh(self):
        # Bug: the cache was keyed by name[:40] + size, so this reused the first song's beats and key.
        ad.analyze(self.song, self.work, tracker=self.tracker)
        other = self.tmp / "b" / "song.wav"; other.parent.mkdir()
        same_size_variant(self.song, other, seed=1)
        got = ad.analyze(other, self.work, tracker=self.tracker)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(got["source_sha256"], automix.recordings.file_sha256(other))

    def test_a_cache_file_that_does_not_match_its_source_is_refused(self):
        ad.analyze(self.song, self.work, tracker=self.tracker)
        for f in self.work.glob("analysis_*.json"):
            d = json.loads(f.read_text()); d["source_sha256"] = "0" * 64; f.write_text(json.dumps(d))
        for f in self.work.glob("beats_*.json"):
            d = json.loads(f.read_text()); d["source_sha256"] = "0" * 64; f.write_text(json.dumps(d))
        got = ad.analyze(self.song, self.work, tracker=self.tracker)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(got["source_sha256"], automix.recordings.file_sha256(self.song))


class StemCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.work = self.tmp / "draft"; self.work.mkdir()
        self.song = self.tmp / "song.wav"
        sf.write(self.song, np.random.default_rng(0).normal(0, 0.1, (22050 * 3, 2)), 22050, subtype="FLOAT")
        self.calls = 0

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def splitter(self, path):
        self.calls += 1
        x, sr = sf.read(path, dtype="float32", always_2d=True)
        return {"drums": x * 0.1, "bass": x * 0.2, "other": x * 0.3, "vocals": x * 0.4}, sr

    def test_unchanged_source_reuses_validated_stems(self):
        a = ad.separate(self.song, "bed", self.work, splitter=self.splitter)
        b = ad.separate(self.song, "bed", self.work, splitter=self.splitter)
        self.assertEqual(self.calls, 1)
        self.assertEqual(a, b)

    def test_a_different_song_in_the_same_job_does_not_reuse_or_overwrite_the_old_stems(self):
        # Bug: stems were reused whenever <tag>_<stem>.wav existed, so re-drafting a job with a different
        # song silently used the previous song's stems.
        first = ad.separate(self.song, "bed", self.work, splitter=self.splitter)
        before = {k: v.read_bytes() for k, v in first.items()}
        other = self.tmp / "other.wav"; same_size_variant(self.song, other, seed=2)
        second = ad.separate(other, "bed", self.work, splitter=self.splitter)
        self.assertEqual(self.calls, 2)
        self.assertNotEqual(first["vocals"], second["vocals"])
        self.assertEqual({k: v.read_bytes() for k, v in first.items()}, before)

    def test_a_damaged_stem_is_refused_and_kept_aside_not_deleted(self):
        first = ad.separate(self.song, "bed", self.work, splitter=self.splitter)
        first["vocals"].write_bytes(b"truncated")
        again = ad.separate(self.song, "bed", self.work, splitter=self.splitter)
        self.assertEqual(self.calls, 2)
        self.assertGreater(again["vocals"].stat().st_size, 100)
        self.assertTrue(any(p.name.startswith(first["vocals"].parent.name + ".invalid") for p in first["vocals"].parent.parent.iterdir()))

    def test_the_manifest_records_source_model_and_stem_hashes(self):
        out = ad.separate(self.song, "bed", self.work, splitter=self.splitter)
        m = json.loads((out["vocals"].parent / "manifest.json").read_text())
        self.assertEqual(m["source_sha256"], automix.recordings.file_sha256(self.song))
        self.assertIn("separator", m)
        self.assertEqual(m["stems"]["vocals"]["sha256"], automix.recordings.file_sha256(out["vocals"]))

    def test_the_instrumental_bed_is_never_rewritten_under_a_name_an_older_spec_uses(self):
        stems = ad.separate(self.song, "bed", self.work, splitter=self.splitter)
        out1, removed = ad.prepare_bed_file(self.song, stems, 0.0, 3.0, self.work)
        self.assertTrue(removed)
        before = out1.read_bytes()
        other = self.tmp / "other.wav"; same_size_variant(self.song, other, seed=3)
        out2, _ = ad.prepare_bed_file(other, ad.separate(other, "bed", self.work, splitter=self.splitter), 0.0, 3.0, self.work)
        self.assertNotEqual(out1, out2)
        self.assertEqual(out1.read_bytes(), before)


class RenderIdentityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        d = self.tmp
        sf.write(d / "bed.wav", click_track(30, first_s=0.25), SR, subtype="FLOAT")
        sf.write(d / "vox.wav", tone_bursts(20, starts=[5.0]), SR, subtype="FLOAT")
        self.spec = {
            "name": "identity", "out_dir": str(d / "out"), "bpm": 120.0, "bars": 4, "tail_s": 1.0, "target_lufs": -16.0,
            "sections": [{"name": "verse", "kind": "verse", "bars": [0, 2]}, {"name": "drop", "kind": "drop", "bars": [2, 4]}],
            "sources": {"bed": {"file": str(d / "bed.wav"), "beat_s": BEAT, "offset_s": 0.25},
                        "vox": {"file": str(d / "vox.wav"), "mono": True}},
            "beds": [{"sources": ["bed"], "lane": "drums", "at_bar": 0, "from_bar": 2, "bars": 2, "gain_db": -12.0},
                     {"sources": ["bed"], "lane": "drums", "at_bar": 2, "from_bar": 2, "bars": 2, "gain_db": 0.0}],
            "vocal": {"source": "vox", "slots": [{"at_bar": 1, "start": 5.0, "end": 6.0, "offset_beats": 0.0}]},
            "mix": {"vocal_over_bed_db": 0.0, "ride": 1.0, "hall_db": -20.0, "delay_db": -40.0},
            "gates": {"key_share_min": 0.0, "vocal_vs_rest_drop_db": [-60.0, 60.0]},
        }

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_same_spec_with_changed_source_audio_is_a_different_render(self):
        # Bug: the run id hashed only the spec text, so new audio under the same file name overwrote the old
        # run, and its rating then described audio nobody had heard.
        run1, _ = automix.render(self.spec)
        mix1 = (run1 / "mix.wav").read_bytes()
        bed = Path(self.spec["sources"]["bed"]["file"])
        same_size_variant(bed, self.tmp / "bed2.wav", seed=4); os.replace(self.tmp / "bed2.wav", bed)
        run2, _ = automix.render(self.spec)
        self.assertNotEqual(run1.name, run2.name)
        self.assertEqual((run1 / "mix.wav").read_bytes(), mix1)

    def test_a_completed_run_is_never_rewritten(self):
        run1, card1 = automix.render(self.spec)
        stamp = {p.name: p.stat().st_mtime_ns for p in run1.iterdir()}
        run2, card2 = automix.render(self.spec)
        self.assertEqual(run1, run2)
        self.assertEqual({p.name: p.stat().st_mtime_ns for p in run2.iterdir()}, stamp)
        self.assertEqual(card1["passed"], card2["passed"])

    def test_provenance_names_exact_sources_settings_code_tools_and_parent(self):
        spec = json.loads(json.dumps(self.spec)); spec["notes"] = {"parent_run": "abc123", "reason": "test"}
        run, _ = automix.render(spec)
        p = json.loads((run / "provenance.json").read_text())
        self.assertEqual(p["id"], run.name)
        self.assertEqual(p["identity"]["sources"]["bed"]["sha256"], automix.recordings.file_sha256(self.spec["sources"]["bed"]["file"]))
        self.assertEqual(p["identity"]["settings"], ar.spec_core(spec))
        self.assertIn("automix.py", p["identity"]["code"])
        self.assertIn("ffmpeg", p["identity"]["tools"])
        self.assertEqual(p["parent"], "abc123")
        self.assertEqual(automix.render_id(spec), run.name)                 # reproducible from the inputs

    def test_a_folder_already_at_the_id_that_is_not_a_completed_run_is_left_alone(self):
        rid = automix.render_id(self.spec)
        stray = Path(self.spec["out_dir"]) / "runs" / rid
        stray.mkdir(parents=True); (stray / "mix.wav").write_bytes(b"someone else's file")
        with self.assertRaises(RuntimeError):
            automix.render(self.spec)
        self.assertEqual((stray / "mix.wav").read_bytes(), b"someone else's file")

    def test_the_rating_log_uses_the_full_render_id(self):
        run, card = automix.render(self.spec)
        h = ar.history(Path(self.spec["out_dir"]) / "ratings.jsonl")
        self.assertIn(run.name, h)
        self.assertEqual(h[run.name]["passed"], card["passed"])


class PreparedSourceCacheTests(unittest.TestCase):
    def test_a_stretched_source_is_cached_by_content_not_by_path_and_date(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            src = d / "s.wav"; sf.write(src, click_track(4, first_s=0.0), SR, subtype="FLOAT")
            cfg = {"file": str(src), "time_ratio": 1.0}
            a, _, _ = automix.prepare_source("s", cfg, BEAT, d / "work")
            stat = src.stat()
            same_size_variant(src, d / "t.wav", seed=5); os.replace(d / "t.wav", src)
            os.utime(src, ns=(stat.st_atime_ns, stat.st_mtime_ns))         # same name, size and mtime
            b, _, _ = automix.prepare_source("s", cfg, BEAT, d / "work")
            self.assertFalse(np.array_equal(a, b))


if __name__ == "__main__":
    unittest.main()
