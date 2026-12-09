import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import numpy as np
import soundfile as sf

import catalog
import library_index as index
import library_passages as passages
import recordings


def build_fixture():
    grid = dict(beats=list(np.arange(41) * 0.5), downbeats=list(np.arange(11) * 2.0), confidence=0.9)
    bars = []
    for i in range(10):
        bars.append(
            dict(
                bar=i + 1,
                start=2.0 * i,
                end=2.0 * i + 2,
                beats=4,
                inferred_meter=None,
                drums=-20,
                bass=-22,
                low=-31 if i < 8 else -16,
                other=-22,
                music=-29 + i * 0.6 if i < 8 else -17,
                tops=-35,
                attacks=4,
                onset_rise_db=8,
                vocals=-65,
                vocal_p95=-58,
                vocal_peak=-52,
                foreground_frames=0,
            )
        )
    return bars, grid


class MusicCues(unittest.TestCase):
    def test_precise_eight_bar_lead_and_two_clear_bars(self):
        bars, grid = build_fixture()
        (hit,) = passages.build_drops(bars, grid)
        self.assertEqual((hit["start"], hit["drop"], hit["end"]), (0.0, 16.0, 20.0))
        self.assertEqual(
            (hit["first_bar"], hit["last_bar"], hit["drop_bar"], hit["clear_through_bar"]), (1, 8, 9, 10)
        )
        self.assertFalse(hit["uncertain"])
        grid["confidence"] = 0.4
        self.assertTrue(passages.build_drops(bars, grid)[0]["uncertain"])

    def test_rejects_a_brief_vocal_in_second_drop_bar(self):
        bars, grid = build_fixture()
        bars[-1]["foreground_frames"] = 1
        self.assertEqual(passages.build_drops(bars, grid), [])

    def test_kick_can_supply_the_low_end_but_a_midbar_rise_is_not_a_landing(self):
        bars, grid = build_fixture()
        for b in bars:
            b["bass"] = -80
        self.assertEqual(len(passages.build_drops(bars, grid)), 1)
        bars[8]["onset_rise_db"] = 1
        self.assertEqual(passages.build_drops(bars, grid), [])

    def test_flat_lead_and_widely_irregular_bars_do_not_become_builds(self):
        bars, grid = build_fixture()
        for b in bars[:8]:
            b["music"] = -24
        self.assertEqual(passages.build_drops(bars, grid), [])
        bars, grid = build_fixture()
        bars[4]["end"] -= 1
        self.assertEqual(passages.build_drops(bars, grid), [])

    def test_only_bridge_a_gap_with_agreeing_tempo_and_phase_on_both_sides(self):
        beats = np.arange(81) * 0.5
        raw = np.r_[np.arange(0, 12, 2), 12.6, 15.1, np.arange(16, 32, 2)]
        fixed, spans = passages.bridge_downbeats(beats, raw)
        np.testing.assert_allclose(fixed, np.arange(0, 32, 2))
        self.assertEqual(spans, [(10.0, 16.0, 4)])
        off = np.r_[np.arange(0, 12, 2), 12.6, 15.1, np.arange(16.5, 32.5, 2)]
        self.assertFalse(passages.bridge_downbeats(beats, off)[1])


def words(text="Hold the line."):
    return {
        "words": [
            dict(text=t, start=0.2 + i * 0.3, end=0.48 + i * 0.3, probability=0.97)
            for i, t in enumerate(text.split())
        ]
    }


class SpeechCues(unittest.TestCase):
    def search(self, tx, quote="Hold the line.", levels=None):
        if levels is None:
            levels = np.r_[np.full(110, -18), np.full(1500, -55)]
        return passages.clean_lines(tx, quote, len(levels) / 100, levels, 0.01)

    def test_complete_clean_line_has_a_real_tail_and_fits_the_source(self):
        (hit,) = self.search(words())
        self.assertLess(hit["start"], 0.2)
        self.assertGreater(hit["end"], 1.08)
        self.assertGreater(hit["decay_db"], 9)
        self.assertLess(hit["end"] - hit["start"], 12)

    def test_no_match_for_profane_missing_word_censored_or_unfinished_line(self):
        for tx, ref in [
            (words("Hold the shit."), "Hold the shit."),
            (words("Hold the line,"), "Hold the line."),
            (words(), "Hold the line forever."),
            (words("Hold the sh*t."), "Hold the sh*t."),
        ]:
            self.assertFalse(self.search(tx, ref))

    def test_end_still_loud_or_next_word_too_close(self):
        self.assertFalse(self.search(words(), levels=np.full(300, -18)))
        tx = words()
        tx["words"].append(dict(text="Next.", start=1.18, end=1.6, probability=0.99))
        self.assertFalse(self.search(tx))

    def test_complete_voice_can_end_over_continuing_music(self):
        tx = words()
        levels = np.full(300, -18)
        (hit,) = passages.clean_lines(tx, "Hold the line.", 3.0, levels, 0.01, [(0.2, 1.13), (1.8, 2.2)])
        self.assertEqual(hit["boundary"], "voice stops; background continues")
        self.assertGreater(hit["end"], 1.13)
        self.assertFalse(passages.clean_lines(tx, "Hold the line.", 3.0, levels, 0.01, [(0.2, 2.8)]))

    def test_strict_duration_includes_padding(self):
        tx = words()
        tx["words"][-1]["end"] = 12.2
        self.assertFalse(self.search(tx))


class CatalogRoundTrip(unittest.TestCase):
    def test_export_preserves_floating_point_peaks_and_reuses_the_same_wav(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "Full scale.wav"
            audio = np.array([0, 1.12, -1.05, 0], dtype=np.float32)
            sf.write(source, audio, 8000, subtype="FLOAT")
            row = dict(
                file=str(source),
                start=0,
                end=len(audio) / 8000,
                first_bar=1,
                last_bar=8,
                drop_bar=9,
                uncertain=True,
                ordinal_uncertain=True,
            )
            cue = index.export_cue(root, "music", row)
            self.assertEqual(cue, index.export_cue(root, "music", row))
            self.assertIn("build bars 1-8 into drop 9 - check downbeat", cue.name)
            self.assertEqual(sf.info(cue).subtype, "FLOAT")
            np.testing.assert_array_equal(sf.read(cue, dtype="float32")[0], audio)

    def test_frozen_cohort_index_query_and_report_on_repeat_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = root / "Music"
            gems = lib / "Voice-Gems"
            gems.mkdir(parents=True)
            db = root / "catalog.sqlite3"
            folder = root / "output"
            sr = 16000
            samples = np.sin(2 * np.pi * 440 * np.arange(sr * 3) / sr) * 0.2
            voice = gems / "One.wav"
            source = lib / "Only song.wav"
            sf.write(source, samples, sr)
            voice_signal = samples.copy()
            voice_signal[round(1.08 * sr) :] = 0
            sf.write(voice, voice_signal, sr)
            (gems / "gems-catalog.json").write_text(
                json.dumps([dict(name=voice.name, title="One", quote="Hold the line.")])
            )
            rid = catalog.register_file(db, source, "test")
            stems = {}
            for i, role in enumerate(passages.ROLES):
                p = root / (role + ".wav")
                sf.write(p, samples / (i + 2), sr)
                stems[role] = (p, recordings.file_sha256(p))
            catalog.record_stems(db, rid, "test separator", stems)
            transcript = root / "One.json"
            transcript.write_text(
                json.dumps(dict(words(), engine="test", language="en", audio_duration_secs=3.0))
            )
            with (
                patch.object(index.automix_words, "transcribe_local", return_value=transcript),
                patch.object(index, "speech_activity", return_value={recordings.file_sha256(voice): []}),
                redirect_stdout(io.StringIO()),
            ):
                index.build(db, folder, lib, "both")
                first = index.read(folder / "speech.json")
                sf.write(gems / "Added later.wav", samples * 0.3, sr)
                index.build(db, folder, lib, "both")
                self.assertEqual(first, index.read(folder / "speech.json"))
                index.report(db, folder, clips=True)
            inv, hits = index.query(db, folder, "speech")
            self.assertEqual(len(inv), 1)
            self.assertEqual([(h["file"], h["text"]) for h in hits], [(str(voice), "Hold the line.")])
            self.assertEqual(index.query(db, folder, "music")[1], [])
            self.assertEqual(len(catalog.transcripts_of(db, recordings.file_sha256(voice))), 1)
            rows = list(
                csv.DictReader(io.StringIO((folder / "Audition cues.csv").read_text(encoding="utf-8-sig")))
            )
            self.assertEqual((rows[0]["file"], rows[0]["build_bars"]), (str(voice), ""))
            cue = Path(rows[0]["cue_wav"])
            self.assertEqual(cue.parent, folder / "Speech cues")
            self.assertTrue(cue.name.startswith("Hold the line - One"))
            decoded, cue_rate = sf.read(cue)
            original, _ = sf.read(voice)
            self.assertEqual(cue_rate, sr)
            self.assertEqual(sf.info(cue).subtype, "PCM_24")
            first_frame = round(hits[0]["start"] * sr)
            last_frame = round(hits[0]["end"] * sr)
            np.testing.assert_allclose(decoded, original[first_frame:last_frame], atol=2**-23, rtol=0)
            self.assertIn(voice.as_uri(), (folder / "Audition index.html").read_text(encoding="utf8"))
            sf.write(voice, samples * 0.44, sr)
            with self.assertRaises(recordings.Unresolved):
                index.query(db, folder, "speech")


if __name__ == "__main__":
    unittest.main()
