"""Acceptance tests for the music catalog's analysis records.

What these protect, in Pete's terms:
  - whatever was already worked out about a song (tempo, beats, key, sections, stems, lyrics) is found again
    next session, by the song's content, wherever the file now lives;
  - an estimate (key, chords, meter, sections) is never stored or shown as a measured fact;
  - importing old caches never edits them, and never pins an analysis on a different song that shares a name;
  - a generated blend is never offered as an original source.
"""
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

import catalog as cat
import feedback as fb
import recordings as rec


def tone(path, hz, seconds=0.5, sr=22050):
    t = np.arange(int(seconds * sr)) / sr
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, 0.2 * np.sin(2 * np.pi * hz * t), sr, subtype="PCM_16")
    return Path(path)


def snapshot(folder):
    return {str(p): p.read_bytes() for p in sorted(Path(folder).rglob("*")) if p.is_file()}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "library.sqlite3"
        self.store = self.tmp / "store"
        self.lib = self.tmp / "Music"
        self.song = tone(self.lib / "Song A.wav", 220)
        self.other = tone(self.lib / "Song B.wav", 330)
        tone(self.lib / "DJ-Blends" / "Blend.wav", 440)
        rec.scan(self.db, self.lib, generated=[self.lib / "DJ-Blends"])
        self.sha = rec.file_sha256(self.song)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def payload(self, **extra):
        return {"duration": 0.5, "bpm": 120.0, "key": "A minor", "key_confidence": 0.74, "lufs": -14.0,
                "beats": [0.0, 0.5, 1.0], "sections": [{"time": 0.0, "label": "intro"}, {"time": 0.25, "label": "verse"}],
                **extra}


class RecordAndRead(Base):
    def test_recording_the_same_analysis_twice_keeps_one_row_and_one_file(self):
        a1 = cat.record_analysis(self.db, self.sha, "dj-mix", "4:test", {}, self.payload(), source="test")
        a2 = cat.record_analysis(self.db, self.sha, "dj-mix", "4:test", {}, self.payload(), source="test")
        self.assertEqual(a1, a2)
        self.assertEqual(len(cat.analyses(self.db, self.sha)), 1)
        self.assertEqual(len(list(self.store.rglob("*.json"))), 1)

    def test_identical_bytes_at_another_path_find_the_same_analysis(self):
        cat.record_analysis(self.db, self.sha, "dj-mix", "4:test", {}, self.payload(), source="test")
        copy = self.tmp / "elsewhere" / "renamed copy.wav"
        copy.parent.mkdir()
        shutil.copy(self.song, copy)
        rec.scan(self.db, copy.parent)
        f = cat.facts(self.db, copy)
        self.assertEqual(f["recording"], self.sha)
        self.assertEqual(len(f["analyses"]), 1)
        self.assertEqual({Path(p).name for p in f["locations"]}, {"Song A.wav", "renamed copy.wav"})

    def test_key_is_a_model_estimate_with_its_confidence(self):
        cat.record_analysis(self.db, self.sha, "dj-mix", "4:test", {}, self.payload(), source="test")
        key = [c for c in cat.claims(self.db, self.sha) if c["field"] == "key"][0]
        self.assertEqual(key["kind"], "model_estimate")
        self.assertEqual(key["value"], "A minor")
        self.assertAlmostEqual(key["confidence"], 0.74)

    def test_unknown_fields_are_estimates_and_loudness_is_measured(self):
        cat.record_analysis(self.db, self.sha, "dj-mix", "4:test", {}, self.payload(foo=3), source="test")
        kinds = {c["field"]: c["kind"] for c in cat.claims(self.db, self.sha)}
        self.assertEqual(kinds["foo"], "model_estimate")
        self.assertEqual(kinds["bpm"], "model_estimate")
        self.assertEqual(kinds["lufs"], "measured")
        self.assertEqual(kinds["duration"], "measured")

    def test_sections_are_spans_on_the_recordings_clock(self):
        cat.record_analysis(self.db, self.sha, "dj-mix", "4:test", {}, self.payload(), source="test")
        secs = [c for c in cat.claims(self.db, self.sha) if c["field"] == "section"]
        self.assertEqual([(c["value"], c["start_s"], c["end_s"]) for c in secs], [("intro", 0.0, 0.25), ("verse", 0.25, 0.5)])

    def test_arrays_stay_in_the_store_and_a_tampered_file_is_refused(self):
        cat.record_analysis(self.db, self.sha, "dj-mix", "4:test", {}, self.payload(), source="test")
        self.assertFalse(any(c["field"] == "beats" for c in cat.claims(self.db, self.sha)))
        a = cat.analyses(self.db, self.sha)[0]
        self.assertEqual(cat.load_payload(self.db, a["id"])["beats"], [0.0, 0.5, 1.0])
        f = next(self.store.rglob("*.json"))
        f.write_text(f.read_text().replace("A minor", "C major"))
        with self.assertRaises(cat.StoreCorrupt):
            cat.load_payload(self.db, a["id"])

    def test_a_human_annotation_comes_first_and_keeps_the_estimate(self):
        cat.record_analysis(self.db, self.sha, "dj-mix", "4:test", {}, self.payload(), source="test")
        cat.annotate(self.db, self.song, "key", "C major", author="Pete", note="heard it on piano")
        keys = [c for c in cat.claims(self.db, self.sha) if c["field"] == "key"]
        self.assertEqual([(c["kind"], c["value"]) for c in keys], [("human_annotation", "C major"), ("model_estimate", "A minor")])

    def test_an_unregistered_recording_is_refused(self):
        with self.assertRaises(cat.NotRegistered):
            cat.record_analysis(self.db, "0" * 64, "dj-mix", "4:test", {}, self.payload(), source="test")


class ImportExisting(Base):
    def job(self):
        return self.tmp / "Archive" / "Job-01"

    def test_content_keyed_draft_cache_imports_once(self):
        d = self.job() / "draft"
        d.mkdir(parents=True)
        (d / f"analysis_{self.sha[:16]}_abcd1234.json").write_text(json.dumps(
            {"file": str(self.song), "duration": 0.5, "bpm": 120.0, "key": "A minor", "source_sha256": self.sha,
             "analyzer": "draft-analysis-2", "tracker": "beat_this-1.1.0", "target_period": None}))
        (d / f"beats_{self.sha[:16]}_ffff0000.json").write_text(json.dumps(
            {"source": str(self.song), "source_sha256": self.sha, "tracker": "beat_this-1.1.0", "beats": [0.1, 0.6], "downbeats": [0.1]}))
        before = snapshot(self.job())
        r1 = cat.import_draft_caches(self.db, self.tmp / "Archive")
        r2 = cat.import_draft_caches(self.db, self.tmp / "Archive")
        self.assertEqual(r1["imported"], 2)
        self.assertEqual(r2["imported"], 0)
        self.assertEqual(r2["present"], 2)
        self.assertEqual({a["analyzer"] for a in cat.analyses(self.db, self.sha)}, {"draft-analysis-2", "beat_this-1.1.0"})
        self.assertEqual(snapshot(self.job()), before)

    def test_legacy_name_size_cache_imports_only_when_the_file_still_matches(self):
        d = self.job() / "draft"
        d.mkdir(parents=True)
        size = self.song.stat().st_size
        (d / f"analysis_Song A_{size}_x.json").write_text(json.dumps({"file": str(self.song), "duration": 0.5, "bpm": 120.0, "key": "A minor"}))
        (d / "analysis_Song Gone_999_x.json").write_text(json.dumps({"file": str(self.tmp / "gone" / "Song Gone.wav"), "key": "B minor"}))
        (d / "analysis_Song B_1_x.json").write_text(json.dumps({"file": str(self.other), "key": "E minor"}))   # size no longer matches
        r = cat.import_draft_caches(self.db, self.tmp / "Archive")
        self.assertEqual(r["imported"], 1)
        self.assertEqual(len(r["skipped"]), 2)
        a = cat.analyses(self.db, self.sha)[0]
        self.assertEqual(a["identity_basis"], "legacy name/size cache")
        self.assertEqual(cat.analyses(self.db, rec.file_sha256(self.other)), [])

    def test_legacy_beat_list_takes_its_identity_from_the_sibling_analysis(self):
        # Old beats_<name>_<size>.json files hold only [beats, downbeats]; the analysis with the same name and size
        # key in the same folder records which file it was.
        d = self.job() / "draft"
        d.mkdir(parents=True)
        size = self.song.stat().st_size
        (d / f"analysis_Song A_{size}_0.5.json").write_text(json.dumps({"file": str(self.song), "bpm": 120.0}))
        (d / f"beats_Song A_{size}.json").write_text(json.dumps([[0.1, 0.6], [0.1]]))
        (d / "beats_Orphan_123.json").write_text(json.dumps([[0.1], [0.1]]))
        r = cat.import_draft_caches(self.db, self.tmp / "Archive")
        self.assertEqual(r["imported"], 2)
        self.assertEqual(len(r["skipped"]), 1)
        beats = [a for a in cat.analyses(self.db, self.sha) if a["analyzer"].startswith("beat_this")][0]
        self.assertEqual(cat.load_payload(self.db, beats["id"]), {"beats": [0.1, 0.6], "downbeats": [0.1]})

    def test_djmix_rows_import_and_unregistered_hashes_are_skipped(self):
        src = self.tmp / "djmix.sqlite3"
        with closing_db(src) as c:
            c.execute("CREATE TABLE analyses (sha256 TEXT, version TEXT, data TEXT, PRIMARY KEY (sha256,version))")
            c.execute("INSERT INTO analyses VALUES (?,?,?)", (self.sha, "4:x", json.dumps(self.payload())))
            c.execute("INSERT INTO analyses VALUES (?,?,?)", ("f" * 64, "4:x", json.dumps(self.payload())))
        before = src.read_bytes()
        r = cat.import_djmix(self.db, src)
        self.assertEqual((r["imported"], len(r["skipped"])), (1, 1))
        self.assertEqual(src.read_bytes(), before)

    def test_score_video_tracks_are_linked_not_copied(self):
        with closing_db(self.db) as c:
            c.execute("CREATE TABLE IF NOT EXISTS tracks(hash TEXT, version TEXT, data TEXT NOT NULL, PRIMARY KEY(hash,version))")
            c.execute("INSERT INTO tracks VALUES (?,?,?)", (self.sha, "sig1", json.dumps({"key": "G minor", "margin": 0.05, "bpm": 96.0, "meter": 4})))
        r = cat.link_scorevideo(self.db)
        self.assertEqual(r["linked"], 1)
        a = cat.analyses(self.db, self.sha)[0]
        self.assertEqual((a["analyzer"], a["payload_sha256"], a["payload_ref"]), ("score-video", None, "tracks:sig1"))
        kinds = {c["field"]: c["kind"] for c in cat.claims(self.db, self.sha)}
        self.assertEqual((kinds["key"], kinds["meter"]), ("model_estimate", "model_estimate"))
        self.assertEqual(cat.load_payload(self.db, a["id"])["key"], "G minor")
        with closing_db(self.db) as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM tracks").fetchone()[0], 1)

    def test_stem_receipts_link_stems_to_their_source(self):
        folder = self.tmp / "stems" / "x"
        stems = {n: tone(folder / f"{n}.wav", hz) for n, hz in (("vocals", 500), ("drums", 600))}
        (folder / "manifest.json").write_text(json.dumps({"source": str(self.song), "source_sha256": self.sha, "separator": "torchaudio-2.8 HDEMUCS",
            "stems": {n: {"file": p.name, "sha256": rec.file_sha256(p)} for n, p in stems.items()}}))
        r = cat.import_stems(self.db, self.tmp / "stems")
        self.assertEqual(r["imported"], 2)
        got = cat.stems_of(self.db, self.sha)
        self.assertEqual({s["stem"] for s in got}, {"vocals", "drums"})
        with closing_db(self.db) as c:
            parent = c.execute("SELECT parent FROM recordings WHERE id=?", (rec.file_sha256(stems["vocals"]),)).fetchone()[0]
        self.assertEqual(parent, self.sha)


class StemReceiptsAreChecked(Base):
    def receipt(self, folder, entries):
        (folder / "manifest.json").write_text(json.dumps({"source": str(self.song), "source_sha256": self.sha,
                                                          "separator": "sep", "stems": entries}))

    def test_a_stem_changed_after_separation_is_not_linked_under_its_old_hash(self):
        folder = self.tmp / "stems" / "x"
        v = tone(folder / "vocals.wav", 500)
        self.receipt(folder, {"vocals": {"file": "vocals.wav", "sha256": rec.file_sha256(v)}})
        st = v.stat()
        tone(v, 510)                                              # rewritten after the receipt, same size
        os.utime(v, ns=(st.st_atime_ns, st.st_mtime_ns))          # and the same timestamp, as a fast rewrite can have
        r = cat.import_stems(self.db, self.tmp / "stems")
        self.assertEqual(r["imported"], 0)
        self.assertTrue(any("does not match" in s for s in r["skipped"]))
        self.assertEqual(cat.stems_of(self.db, self.sha), [])

    def test_a_receipt_cannot_point_outside_its_own_folder(self):
        folder = self.tmp / "stems" / "x"
        folder.mkdir(parents=True)
        outside = tone(self.tmp / "elsewhere" / "vocals.wav", 500)
        self.receipt(folder, {"vocals": {"file": "../../elsewhere/vocals.wav", "sha256": rec.file_sha256(outside)}})
        r = cat.import_stems(self.db, self.tmp / "stems")
        self.assertEqual(r["imported"], 0)
        self.assertTrue(any("outside" in s for s in r["skipped"]))


class Transcripts(Base):
    def write(self, job, name, duration):
        t = job / "words" / "transcripts" / f"{name}.json"
        t.parent.mkdir(parents=True, exist_ok=True)
        words = [{"text": "Hello", "start": 0.0, "end": 0.2, "type": "word"}, {"text": " ", "start": 0.2, "end": 0.21, "type": "spacing"},
                 {"text": "there.", "start": 0.21, "end": 0.4, "type": "word"}]
        t.write_text(json.dumps({"language_code": "eng", "text": "Hello there.", "words": words, "audio_duration_secs": duration}))
        return t

    def test_a_transcript_links_by_name_and_duration_and_yields_lines(self):
        job = self.tmp / "Archive" / "Job-01"
        tone(job / "draft" / "vocal_vocals.wav", 250)
        rec.scan(self.db, job, kind="derived")
        self.write(job, "vocal_vocals", 0.5)
        r = cat.import_transcripts(self.db, self.tmp / "Archive")
        self.assertEqual(r["imported"], 1)
        sha = rec.file_sha256(job / "draft" / "vocal_vocals.wav")
        lines = [c for c in cat.claims(self.db, sha) if c["field"] == "line"]
        self.assertEqual([(c["value"], c["kind"]) for c in lines], [("Hello there.", "model_estimate")])
        self.assertEqual(cat.transcripts_of(self.db, sha)[0]["identity_basis"], "name + duration")
        self.assertEqual(cat.import_transcripts(self.db, self.tmp / "Archive")["imported"], 0)

    def test_a_name_with_brackets_still_links(self):
        # Review finding: glob read "[Live]" as a character class, so such a transcript was reported unlinked.
        job = self.tmp / "Archive" / "Job-03"
        tone(job / "draft" / "Song [Live].wav", 250)
        rec.scan(self.db, job, kind="derived")
        self.write(job, "Song [Live]", 0.5)
        self.assertEqual(cat.import_transcripts(self.db, self.tmp / "Archive")["imported"], 1)

    def test_a_duration_mismatch_or_missing_audio_is_reported_unlinked(self):
        job = self.tmp / "Archive" / "Job-02"
        tone(job / "draft" / "vocal_vocals.wav", 250)
        rec.scan(self.db, job, kind="derived")
        self.write(job, "vocal_vocals", 1.0)          # audio is 0.5 s
        self.write(job, "nobody", 0.5)                # no audio by that name
        r = cat.import_transcripts(self.db, self.tmp / "Archive")
        self.assertEqual(r["imported"], 0)
        self.assertEqual(len(r["unlinked"]), 2)


class Pairings(Base):
    def test_a_candidate_is_found_from_either_member(self):
        cid = cat.record_candidate(self.db, "ethereal drop with a sung hook", [(self.song, "vocal", 10.0, 26.0), (self.other, "bed", 40.0, 72.0)],
                                   reason="relative keys, 2% stretch", proposer="agent")
        for f in (self.song, self.other):
            hist = cat.pairing_history(self.db, f)
            self.assertEqual([h["candidate"] for h in hist if h["type"] == "candidate"], [cid])

    def test_rendered_pairings_carry_the_latest_verdict(self):
        mix = tone(self.tmp / "Archive" / "Job" / "mix.wav", 700)
        for i in range(3):
            m = tone(self.tmp / "Archive" / f"Job{i}" / "mix.wav", 710 + i)
            fb.register_render(self.db, m, job=f"Job{i}", sources=[("bed", self.other), ("vocal", self.song)])
        art = fb.register_render(self.db, mix, job="Job", sources=[("bed", self.other), ("vocal", self.song)])
        fb.add(self.db, art, who="Pete", wording="two separate songs", wording_kind="verbatim", status="rejected", source="t")
        hist = [h for h in cat.pairing_history(self.db, self.other) if h["type"] == "render"]
        self.assertEqual([h["role"] for h in hist], ["bed"] * 4)
        rejected = [h for h in hist if h["status"] == "rejected"]
        self.assertEqual([h["wording"] for h in rejected], ["two separate songs"])


class Cli(Base):
    def run_cli(self, *args):
        os.environ["DJ_LIBRARY_DB"] = str(self.db)
        try:
            import io
            import contextlib
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cat.main(list(args))
            return code, out.getvalue()
        finally:
            os.environ.pop("DJ_LIBRARY_DB", None)

    def test_a_generated_blend_shows_as_generated_and_is_not_an_original(self):
        blend = self.lib / "DJ-Blends" / "Blend.wav"
        code, out = self.run_cli("show", str(blend))
        self.assertEqual(code, 0)
        self.assertIn("kind: generated", out)
        originals = {r["id"] for r in cat.list_recordings(self.db, "original")}
        self.assertNotIn(rec.file_sha256(blend), originals)
        self.assertIn(self.sha, originals)

    def test_show_on_an_unknown_file_says_so(self):
        stray = tone(self.tmp / "stray.wav", 900)
        code, out = self.run_cli("show", str(stray))
        self.assertNotEqual(code, 0)
        self.assertIn("not in the catalog", out)

    def test_status_counts_claims_by_kind(self):
        cat.record_analysis(self.db, self.sha, "dj-mix", "4:test", {}, self.payload(), source="test")
        code, out = self.run_cli("status")
        self.assertEqual(code, 0)
        st = json.loads(out)
        self.assertEqual(st["analyses"], 1)
        self.assertGreater(st["claims_by_kind"]["model_estimate"], 0)
        self.assertGreater(st["claims_by_kind"]["measured"], 0)


def closing_db(path):
    """sqlite3 connection that commits and closes as a context manager."""
    class _C:
        def __enter__(self):
            self.c = sqlite3.connect(path)
            return self.c

        def __exit__(self, *exc):
            self.c.commit()
            self.c.close()
    return _C()


if __name__ == "__main__":
    unittest.main()
