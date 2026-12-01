"""Acceptance test for the spec-driven renderer, on synthetic audio (no copyrighted material, no samples).

It proves the contract the scorecard and the ratings loop rely on: a spec renders to a run folder named by the
spec's id, beds and vocal phrases land on the bars the spec names, and the run is logged. Needs ffmpeg."""
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

import automix
import automix_ratings as ar

SR = 48000
BEAT = 0.5          # 120 BPM


def click_track(seconds, first_s, beat_s=BEAT, accent_every=4):
    """Clicks on every beat starting at first_s; the first beat of each bar is louder."""
    x = np.zeros((int(seconds * SR), 2))
    burst = np.hanning(240)[:, None] * np.random.default_rng(1).standard_normal((240, 2))
    k, t = 0, first_s
    while t < seconds - 0.05:
        i = int(round(t * SR))
        x[i:i + 240] += burst * (0.5 if k % accent_every == 0 else 0.2)
        k += 1; t += beat_s
    return x


def tone_bursts(seconds, starts, length_s=1.0):
    """A 'vocal': a 440 Hz tone that switches on at each start time."""
    x = np.zeros(int(seconds * SR))
    t = np.arange(int(length_s * SR)) / SR
    for s in starts:
        i = int(s * SR)
        x[i:i + len(t)] += 0.3 * np.sin(2 * np.pi * 440 * t) * np.hanning(len(t)) ** 0.25
    return x


class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name)
        sf.write(d / "bed.wav", click_track(40, first_s=0.25), SR, subtype="FLOAT")     # its bar 0 starts at 0.25 s
        sf.write(d / "vox.wav", tone_bursts(30, starts=[5.0, 12.0]), SR, subtype="FLOAT")
        cls.spec = {
            "name": "synthetic", "out_dir": str(d / "out"), "bpm": 120.0, "bars": 8, "tail_s": 2.0, "target_lufs": -16.0,
            "sections": [{"name": "verse", "kind": "verse", "bars": [0, 4]}, {"name": "drop", "kind": "drop", "bars": [4, 8]}],
            "sources": {"bed": {"file": str(d / "bed.wav"), "beat_s": BEAT, "offset_s": 0.25},
                        "vox": {"file": str(d / "vox.wav"), "mono": True}},
            "beds": [{"sources": ["bed"], "lane": "drums", "at_bar": 0, "from_bar": 2, "bars": 4, "gain_db": -12.0},
                     {"sources": ["bed"], "lane": "drums", "at_bar": 4, "from_bar": 2, "bars": 4, "gain_db": 0.0}],
            "vocal": {"source": "vox", "slots": [{"at_bar": 1, "start": 5.0, "end": 6.0, "offset_beats": 0.0},
                                                 {"at_bar": 5, "start": 12.0, "end": 13.0, "offset_beats": -1.0}]},
            # ride 1.0: the vocal follows the backing's level fully, so the 12 dB louder bed makes a louder drop
            "mix": {"vocal_over_bed_db": 0.0, "ride": 1.0, "hall_db": -20.0, "delay_db": -40.0},
            "gates": {"key_share_min": 0.0, "vocal_vs_rest_drop_db": [-60.0, 60.0]},
            "tunables": {"mix.hall_db": [-26.0, -8.0]},
        }
        cls.run_dir, cls.card = automix.render(cls.spec)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_run_folder_is_named_by_render_id_and_has_every_output(self):
        # The id covers settings, source bytes, code and tools (see test_automix_identity), not the spec text alone.
        self.assertEqual(self.run_dir.name, automix.render_id(self.spec))
        for f in ("spec.json", "render_info.json", "scorecard.json", "provenance.json", "mix.wav", "mix.mp3", "lane-vocals.wav", "lane-drums.wav"):
            self.assertTrue((self.run_dir / f).exists(), f)

    def test_length_is_bars_plus_tail(self):
        self.assertAlmostEqual(sf.info(self.run_dir / "mix.wav").duration, 8 * 4 * BEAT + 2.0, delta=0.01)

    def test_bed_bars_land_on_target_bars(self):
        drums, sr = sf.read(self.run_dir / "lane-drums.wav")
        env = np.abs(drums).mean(1)
        # source bar 2 (an accented click) was asked for at target bars 0 and 4: the loudest click in each
        # target bar must be on its downbeat
        for bar in (0, 1, 4, 5):
            a = int(bar * 4 * BEAT * sr); seg = env[a:a + int(4 * BEAT * sr)]
            self.assertLess(np.argmax(seg) / sr, 0.01, f"bar {bar}")

    def test_vocal_phrases_start_where_the_spec_says(self):
        info = json.loads((self.run_dir / "render_info.json").read_text())
        vox, sr = sf.read(self.run_dir / "lane-vocals.wav")
        env = np.abs(vox).mean(1)
        def on(t0):
            """First moment the vocal reaches a quarter of its own peak near t0 (each phrase has its own level)."""
            win = env[int((t0 - 0.5) * sr): int((t0 + 0.5) * sr)]
            return np.argmax(win > 0.25 * win.max()) / sr + t0 - 0.5
        self.assertAlmostEqual(on(1 * 4 * BEAT), 1 * 4 * BEAT, delta=0.03)                 # on bar 1's downbeat
        self.assertAlmostEqual(on(5 * 4 * BEAT - BEAT), 5 * 4 * BEAT - BEAT, delta=0.03)   # one beat before bar 5
        self.assertEqual([p["bar"] for p in info["placed"]], [1, 5])

    def test_drop_is_louder_than_verse_and_card_says_so(self):
        names = {c["name"]: c for c in self.card["checks"]}
        self.assertGreater(names["drop louder than verse (dB)"]["value"], 6.0)
        self.assertTrue(names["true peak (dBFS)"]["pass"])
        self.assertTrue(names["beat offset in drop (ms)"]["pass"])

    def test_a_distant_slot_is_much_quieter_dry_than_a_normal_one(self):
        base = json.loads(json.dumps(self.spec)); base["mix"]["hall_db"] = -40.0; base["mix"]["delay_db"] = -60.0; base["mix"]["ride"] = 0.0
        base["beds"] = [{"sources": ["bed"], "lane": "drums", "at_bar": 0, "from_bar": 2, "bars": 8, "gain_db": 0.0}]

        def level(distant):
            spec = json.loads(json.dumps(base)); spec["seed"] = 6 + int(distant)
            spec["vocal"]["slots"] = [{"at_bar": 1, "start": 5.0, "end": 6.0, "offset_beats": 0.0},
                                      {"at_bar": 5, "start": 12.0, "end": 13.0, "offset_beats": 0.0, "distant": distant}]
            run_dir, _ = automix.render(spec)
            vox, sr = sf.read(run_dir / "lane-vocals.wav")
            seg = vox[int(10.1 * sr): int(10.9 * sr)]                    # bar 5 = 10.0 s
            return 10 * np.log10((seg ** 2).mean() + 1e-12)

        self.assertLess(level(True), level(False) - 5.0)

    def test_a_vocal_slot_can_reduce_its_reverb_and_delay_send(self):
        # A dry rap verse (wet=0.0) should not leave a long reverb tail after the phrase ends.
        base = json.loads(json.dumps(self.spec)); base["mix"]["hall_db"] = -6.0; base["mix"]["delay_db"] = -40.0; base["mix"]["ride"] = 0.0
        base["beds"] = [{"sources": ["bed"], "lane": "drums", "at_bar": 0, "from_bar": 2, "bars": 8, "gain_db": 0.0}]

        def tail_db(wet):
            spec = json.loads(json.dumps(base)); spec["seed"] = 9 + int(wet * 10)
            spec["vocal"]["slots"] = [{"at_bar": 1, "start": 5.0, "end": 6.0, "offset_beats": 0.0, "wet": wet}]
            run_dir, _ = automix.render(spec)
            vox, sr = sf.read(run_dir / "lane-vocals.wav")
            # 1.2..2.2 s after bar 1 phrase ends (bar 1 = 2.0 s, phrase ends 3.0 s + 0.45 s pad = 3.45 s -> tail at 4.0..5.0 s)
            seg = vox[int(4.0 * sr): int(5.0 * sr)]
            return 10 * np.log10((seg ** 2).mean() + 1e-12)

        self.assertLess(tail_db(0.0), tail_db(1.0) - 15.0)

    def test_a_slot_can_carry_its_own_lead_in_and_tail(self):
        # A held sung note needs its decay: a slot may ask for a longer tail than the default 0.45 s.
        spec = json.loads(json.dumps(self.spec)); spec["mix"]["hall_db"] = -17.0
        spec["vocal"]["slots"] = [{"at_bar": 1, "start": 5.0, "end": 5.6, "offset_beats": 0.0, "pad_before_s": 0.3, "pad_after_s": 1.5}]
        run_dir, _ = automix.render(spec)
        p = json.loads((run_dir / "render_info.json").read_text())["placed"][0]
        self.assertAlmostEqual(p["start_s"], 1 * 4 * BEAT - 0.3, delta=0.02)
        self.assertAlmostEqual(p["end_s"] - p["start_s"], 0.3 + 0.6 + 1.5, delta=0.03)

    def test_speech_is_placed_on_its_bar_and_reported_with_the_vocal(self):
        d = Path(self.tmp.name)
        sf.write(d / "talk.wav", tone_bursts(20, starts=[2.0], length_s=1.5), SR, subtype="FLOAT")
        spec = json.loads(json.dumps(self.spec)); spec["mix"]["hall_db"] = -18.0
        spec["sources"]["talk"] = {"file": str(d / "talk.wav"), "mono": True}
        spec["speech"] = {"source": "talk", "slots": [{"at_bar": 3, "start": 2.0, "end": 3.5}]}
        run_dir, card = automix.render(spec)
        info = json.loads((run_dir / "render_info.json").read_text())
        talk = [p for p in info["placed"] if p.get("kind") == "speech"]
        self.assertEqual(len(talk), 1)
        self.assertAlmostEqual(talk[0]["start_s"], 3 * 4 * BEAT - 0.10, delta=0.02)      # bar 3, minus its lead-in pad
        vox, sr = sf.read(run_dir / "lane-vocals.wav")
        seg = np.abs(vox[int(6.1 * sr): int(7.3 * sr)]).mean()                            # bar 3 = 6.0 s: nothing sung there
        quiet = np.abs(vox[int(14.5 * sr): int(15.5 * sr)]).mean()
        self.assertGreater(seg, 5 * quiet)

    def test_two_speech_sources_can_share_one_mix(self):
        d = Path(self.tmp.name)
        sf.write(d / "talk_a.wav", tone_bursts(20, starts=[2.0], length_s=1.0), SR, subtype="FLOAT")
        sf.write(d / "talk_b.wav", tone_bursts(20, starts=[4.0], length_s=1.0), SR, subtype="FLOAT")
        spec = json.loads(json.dumps(self.spec)); spec["mix"]["hall_db"] = -16.0
        spec["sources"]["a"] = {"file": str(d / "talk_a.wav"), "mono": True}
        spec["sources"]["b"] = {"file": str(d / "talk_b.wav"), "mono": True}
        spec["speech"] = {"source": "a", "slots": [{"at_bar": 2, "start": 2.0, "end": 3.0},
                                                    {"at_bar": 6, "start": 4.0, "end": 5.0, "source": "b"}]}
        run_dir, card = automix.render(spec)
        vox, sr = sf.read(run_dir / "lane-vocals.wav")
        lvl = lambda t: np.abs(vox[int((t + 0.1) * sr): int((t + 0.9) * sr)]).mean()
        quiet = lvl(14.6)
        self.assertGreater(lvl(2 * 4 * BEAT), 5 * quiet)      # speaker a on bar 2
        self.assertGreater(lvl(6 * 4 * BEAT), 5 * quiet)      # speaker b on bar 6

    def test_speech_slot_honors_custom_tail_pad_to_prevent_bleed(self):
        d = Path(self.tmp.name)
        x = tone_bursts(20, starts=[2.0], length_s=1.0)
        # Loud stray commentator burst 100 ms after the speaker finishes (would bleed into the default 0.35 s tail).
        t = np.arange(int(0.6 * SR)) / SR
        x[int(3.10 * SR): int(3.10 * SR) + len(t)] += 0.8 * np.sin(2 * np.pi * 880 * t)
        sf.write(d / "talk_tight.wav", x, SR, subtype="FLOAT")
        spec = json.loads(json.dumps(self.spec)); spec["mix"]["hall_db"] = -40.0; spec["mix"]["delay_db"] = -60.0
        spec["sources"]["talk_tight"] = {"file": str(d / "talk_tight.wav"), "mono": True}
        spec["speech"] = {"source": "talk_tight", "slots": [{"at_bar": 3, "start": 2.0, "end": 3.0, "pad_after_s": 0.04}]}
        run_dir, _ = automix.render(spec)
        vox, sr = sf.read(run_dir / "lane-vocals.wav")
        # Speaker runs bar 3 (6.0 s) .. 7.0 s; commentator burst would land at 7.10..7.35 s if tail pad were ignored.
        body = np.abs(vox[int(6.2 * sr): int(6.8 * sr)]).mean()
        after = np.abs(vox[int(7.12 * sr): int(7.32 * sr)]).mean()
        self.assertLess(after, body * 0.05)

    def test_a_failing_listening_scorer_cannot_lose_the_render(self):
        # Real case: the scorer crashed the process after the mix was written and before the run was logged.
        import sys
        from unittest.mock import patch
        spec = json.loads(json.dumps(self.spec)); spec["mix"]["hall_db"] = -19.0     # a different render
        with patch.object(automix, "LISTEN_CMD", [sys.executable, "-c", "import sys; sys.exit(3)", "--run"]):
            run_dir, card = automix.render(spec, listen=True)
        h = ar.history(Path(spec["out_dir"]) / "ratings.jsonl")
        self.assertIn(run_dir.name, h)
        self.assertIsNone(h[run_dir.name]["listen"])
        self.assertTrue((run_dir / "mix.wav").exists())

    def test_run_is_logged_for_rating(self):
        log = Path(self.spec["out_dir"]) / "ratings.jsonl"
        h = ar.history(log)
        self.assertIn(self.run_dir.name, h)
        self.assertEqual(h[self.run_dir.name]["passed"], self.card["passed"])


if __name__ == "__main__":
    unittest.main()
