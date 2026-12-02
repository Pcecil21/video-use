"""Acceptance tests for the recording registry: a recording is its content, wherever the file lives."""
import json
from contextlib import closing
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

import recordings as rec


def tone(path, hz, seconds=1.0, sr=22050):
    """A tiny real WAV so ffprobe has something to read."""
    t = np.arange(int(seconds * sr)) / sr
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, 0.2 * np.sin(2 * np.pi * hz * t), sr, subtype="PCM_16")
    return Path(path)


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "library.sqlite3"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_relocated_recording_resolves_from_its_old_path_by_content(self):
        # The real case: the catalog and every spec point at C:\Users\pceci\Music; the files now live on D:.
        old = tone(self.tmp / "old" / "Song A.wav", 440)
        rec.scan(self.db, old.parent)
        new = self.tmp / "new" / "Song A.wav"
        new.parent.mkdir()
        shutil.move(old, new)
        rec.scan(self.db, new.parent)
        got = rec.resolve(self.db, str(old))
        self.assertEqual(Path(got["path"]), new)
        self.assertEqual(got["recording"], rec.file_sha256(new))
        self.assertEqual(got["how"], "relocated")

    def test_a_similarly_named_file_with_different_content_is_never_substituted(self):
        old = tone(self.tmp / "old" / "Song A.wav", 440)
        rec.scan(self.db, old.parent)
        old.unlink()
        tone(self.tmp / "new" / "Song A.wav", 660)          # same name, different recording
        rec.scan(self.db, self.tmp / "new")
        with self.assertRaises(rec.Unresolved):
            rec.resolve(self.db, str(old))

    def test_an_unknown_missing_path_is_refused(self):
        with self.assertRaises(rec.Unresolved):
            rec.resolve(self.db, str(self.tmp / "never" / "existed.mp3"))

    def test_a_changed_file_is_detected_and_its_old_content_is_not_claimed(self):
        f = tone(self.tmp / "lib" / "Song.wav", 440)
        before = rec.scan(self.db, f.parent) and rec.file_sha256(f)
        tone(f, 550)                                        # edited in place
        os.utime(f, None)
        with self.assertRaises(rec.Unresolved):
            rec.resolve(self.db, str(f), expected=before)
        rec.scan(self.db, f.parent)
        self.assertNotEqual(rec.resolve(self.db, str(f))["recording"], before)

    def test_identical_content_in_two_places_is_one_recording_with_two_locations(self):
        a = tone(self.tmp / "lib" / "a.wav", 440)
        shutil.copy(a, self.tmp / "lib" / "copy of a.wav")
        report = rec.scan(self.db, a.parent)
        self.assertEqual(report["recordings"], 1)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM locations WHERE missing_since IS NULL").fetchone()[0], 2)

    def test_generated_folders_are_registered_as_generated_not_as_sources(self):
        tone(self.tmp / "lib" / "orig.wav", 440)
        tone(self.tmp / "lib" / "DJ-Blends" / "blend.wav", 330)
        rec.scan(self.db, self.tmp / "lib", generated=[self.tmp / "lib" / "DJ-Blends"])
        with sqlite3.connect(self.db) as db:
            kinds = dict(db.execute("SELECT l.path, r.kind FROM locations l JOIN recordings r ON r.id=l.recording"))
        self.assertEqual(kinds[str(self.tmp / "lib" / "orig.wav")], "original")
        self.assertEqual(kinds[str(self.tmp / "lib" / "DJ-Blends" / "blend.wav")], "generated")

    def test_a_generated_export_is_linked_to_the_render_it_was_copied_from(self):
        render = tone(self.tmp / "archive" / "Job" / "runs" / "abc" / "mix.wav", 330)
        export = self.tmp / "lib" / "DJ-Blends" / "Job.wav"
        export.parent.mkdir(parents=True)
        shutil.copy(render, export)
        rec.scan(self.db, self.tmp / "lib", generated=[export.parent])
        linked = rec.link_renders(self.db, [self.tmp / "archive"])
        self.assertEqual(linked, 1)
        with sqlite3.connect(self.db) as db:
            made = db.execute("SELECT produced_by FROM recordings WHERE id=?", (rec.file_sha256(export),)).fetchone()[0]
            places = {p for (p,) in db.execute("SELECT path FROM locations WHERE recording=?", (rec.file_sha256(export),))}
        self.assertEqual(Path(made), render.parent)                 # the run folder that made it
        self.assertIn(str(render), places)                          # the archive copy is the same recording

    def test_an_original_seen_again_in_the_archive_or_through_a_spec_stays_original(self):
        f = tone(self.tmp / "lib" / "a.wav", 440)
        rec.scan(self.db, f.parent)
        (self.tmp / "archive").mkdir()
        shutil.copy(f, self.tmp / "archive" / "a copy.wav")
        rec.scan(self.db, self.tmp / "archive", kind="derived")
        rec.resolve(self.db, str(f))
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT kind FROM recordings").fetchall(), [("original",)])

    def test_audio_properties_are_recorded(self):
        f = tone(self.tmp / "lib" / "a.wav", 440, seconds=2.0)
        rec.scan(self.db, f.parent)
        with sqlite3.connect(self.db) as db:
            sr, ch, dur = db.execute("SELECT sample_rate, channels, duration_s FROM recordings").fetchone()
        self.assertEqual((sr, ch), (22050, 1))
        self.assertAlmostEqual(dur, 2.0, places=2)

    def test_legacy_catalog_paths_become_history_and_resolve(self):
        # score-video's own `paths` table holds the old C: rows; importing them keeps the analyses reachable.
        f = tone(self.tmp / "D" / "Song.wav", 440)
        sha = rec.file_sha256(f)
        old = str(self.tmp / "C" / "Song.wav")
        with sqlite3.connect(self.db) as db:
            db.execute("CREATE TABLE paths(root TEXT, path TEXT, size INTEGER, mtime INTEGER, hash TEXT, version TEXT, PRIMARY KEY(root,path))")
            db.execute("INSERT INTO paths VALUES (?,?,?,?,?,?)", (str(self.tmp / "C"), old, 1, 1, sha, "v"))
        self.assertEqual(rec.import_legacy(self.db), 1)
        rec.scan(self.db, f.parent)
        self.assertEqual(Path(rec.resolve(self.db, old)["path"]), f)


class CatalogRepairTests(unittest.TestCase):
    """score-video looks recordings up through its own `paths` table, keyed by library root."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "library.sqlite3"
        with sqlite3.connect(self.db) as db:
            db.execute("CREATE TABLE tracks(hash TEXT, version TEXT, data TEXT NOT NULL, PRIMARY KEY(hash,version))")
            db.execute("CREATE TABLE paths(root TEXT, path TEXT, size INTEGER, mtime INTEGER, hash TEXT, version TEXT, PRIMARY KEY(root,path))")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_existing_analyses_are_reused_at_the_new_root_and_generated_audio_is_left_out(self):
        lib = self.tmp / "D"
        song = tone(lib / "Song.wav", 440)
        blend = tone(lib / "DJ-Blends" / "Blend.wav", 330)
        new = tone(lib / "Unanalysed.wav", 550)
        with sqlite3.connect(self.db) as db:
            for f in (song, blend):
                db.execute("INSERT INTO tracks VALUES (?,?,?)", (rec.file_sha256(f), "sig1", "{}"))
        rec.scan(self.db, lib, generated=[lib / "DJ-Blends"])
        report = rec.repair_catalog(self.db, lib)
        with sqlite3.connect(self.db) as db:
            rows = db.execute("SELECT path, hash, version FROM paths WHERE root=?", (str(lib),)).fetchall()
        self.assertEqual(rows, [(str(song), rec.file_sha256(song), "sig1")])
        self.assertEqual(report, {"reused": 1, "generated_skipped": 1, "needs_analysis": [str(new)]})


class SpecResolutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "library.sqlite3"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_historical_spec_gets_a_resolved_copy_and_is_itself_untouched(self):
        old = tone(self.tmp / "C" / "Bed.wav", 220)
        rec.scan(self.db, old.parent)
        new = self.tmp / "D" / "Bed.wav"
        new.parent.mkdir()
        shutil.move(old, new)
        rec.scan(self.db, new.parent)
        job = self.tmp / "job"
        job.mkdir()
        spec_path = job / "spec.json"
        original = {"name": "x", "sources": {"bed": {"file": str(old)}, "gone": {"file": str(self.tmp / "C" / "Lost.wav")}}}
        spec_path.write_text(json.dumps(original))
        before = spec_path.read_bytes()
        report = rec.resolve_spec_file(self.db, spec_path)
        self.assertEqual(spec_path.read_bytes(), before)                       # history preserved
        resolved = json.loads((job / "spec.resolved.json").read_text(encoding="utf-8"))
        self.assertEqual(Path(resolved["sources"]["bed"]["file"]), new)
        self.assertEqual(resolved["source_identity"][str(old)]["recording"], rec.file_sha256(new))
        self.assertEqual(report["unresolved"], [str(self.tmp / "C" / "Lost.wav")])
        self.assertEqual(resolved["sources"]["gone"]["file"], str(self.tmp / "C" / "Lost.wav"))   # left as is, reported

    def test_a_job_folder_moved_after_resolution_is_found_again_through_the_recorded_hashes(self):
        # Real case, 2026-12-01: the whole archive moved from C: to D: after specs had been resolved once.
        # Its stems were never in the library, but the resolved copy recorded each file's hash.
        job = self.tmp / "C-archive" / "job"
        stem = tone(job / "draft" / "vocal_vocals.wav", 300)
        spec_path = job / "spec.json"
        spec_path.write_text(json.dumps({"sources": {"vox": {"file": str(stem)}}}))
        rec.resolve_spec_file(self.db, spec_path)                                  # file still at its path
        moved = self.tmp / "D-archive"
        shutil.move(str(self.tmp / "C-archive"), str(moved))
        rec.scan(self.db, moved, kind="derived")
        report = rec.resolve_spec_file(self.db, moved / "job" / "spec.json")
        self.assertEqual(report["unresolved"], [])
        resolved = json.loads((moved / "job" / "spec.resolved.json").read_text(encoding="utf-8"))
        self.assertEqual(Path(resolved["sources"]["vox"]["file"]), moved / "job" / "draft" / "vocal_vocals.wav")
        self.assertEqual(resolved["source_identity"][str(stem)]["how"], "relocated")

    def test_a_recorded_hash_never_matches_different_audio_at_the_new_place(self):
        job = self.tmp / "C-archive" / "job"
        stem = tone(job / "draft" / "vocal_vocals.wav", 300)
        spec_path = job / "spec.json"
        spec_path.write_text(json.dumps({"sources": {"vox": {"file": str(stem)}}}))
        rec.resolve_spec_file(self.db, spec_path)
        moved = self.tmp / "D-archive"
        shutil.move(str(self.tmp / "C-archive"), str(moved))
        tone(moved / "job" / "draft" / "vocal_vocals.wav", 301)                    # re-separated since: different
        rec.scan(self.db, moved, kind="derived")
        report = rec.resolve_spec_file(self.db, moved / "job" / "spec.json")
        self.assertEqual(report["unresolved"], [str(stem)])


class FreshHashTests(unittest.TestCase):
    """The in-process hash cache is keyed by path, size, mtime and inode. A same-size rewrite inside one timer
    tick keeps all four, so a check that must see the current bytes asks for a fresh hash (found 2026-12-01 when a
    stem-receipt check passed a rewritten stem)."""

    def test_fresh_hash_sees_a_same_size_same_mtime_rewrite(self):
        with tempfile.TemporaryDirectory() as d:
            f = tone(Path(d) / "a.wav", 440)
            old = rec.file_sha256(f)
            st = f.stat()
            tone(f, 660)
            os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
            self.assertEqual(rec.file_sha256(f), old)              # cached: what callers that tolerate it get
            self.assertNotEqual(rec.file_sha256(f, fresh=True), old)
            self.assertEqual(rec.file_sha256(f), rec.file_sha256(f, fresh=True))   # the cache is refreshed


class ScanClassifiesUnclassified(unittest.TestCase):
    """PR #1 review: a song a draft saw first was registered 'unclassified' and a later library scan never
    promoted it, so its pairings were never remembered by the rejected-pairing gate."""

    def test_a_library_scan_promotes_an_unclassified_recording_and_never_demotes_an_original(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "library.sqlite3"
            song = tone(Path(d) / "Music" / "New Song.wav", 440)
            sha = rec.file_sha256(song)
            rec.resolve(db, str(song))                                # first seen at a spec path: unclassified

            def kind():
                with closing(sqlite3.connect(db)) as c:
                    return c.execute("SELECT kind FROM recordings WHERE id=?", (sha,)).fetchone()[0]
            self.assertEqual(kind(), "unclassified")
            rec.scan(db, song.parent)
            self.assertEqual(kind(), "original")
            rec.scan(db, song.parent, kind="derived")                 # an established class is not relabelled
            self.assertEqual(kind(), "original")


if __name__ == "__main__":
    unittest.main()
