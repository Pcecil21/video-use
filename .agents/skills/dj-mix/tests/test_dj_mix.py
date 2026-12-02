"""Regression checks for timing, source identity and editorial fallbacks."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from analysis import ANALYSIS_RATE, _bass_tempo, edge_quiet_seconds
from beats import beat_plan
from planning import plan_mix
from rendering import _clip, _map


def track(name, bpm, key, *, seconds=240, energy=0.5):
    beats = [i * 60 / bpm for i in range(int(seconds * bpm / 60))]
    return dict(path=name, duration=seconds, bpm=bpm, bpm_alternatives=[bpm / 2, bpm * 2],
                beats=beats, downbeats=beats[::4], meter=4, grid_confidence=1, key=key,
                key_confidence=1, sections=[], energy=energy, lufs=-16, warnings=[])


class DJMixTests(unittest.TestCase):
    def test_trim_only_sustained_padding_and_check_both_channels(self):
        signal = np.zeros((3 * 24000, 2), dtype=np.float32)
        signal[24000:60000, 1] = 0.02
        with patch("analysis.audio", return_value=signal):
            source = {"duration": 3, "path": "padded.wav"}
            self.assertAlmostEqual(edge_quiet_seconds(source, tail=False), 0.975)
            self.assertEqual(edge_quiet_seconds(source, tail=True), 0)

    def test_bass_pulse_survives_bright_syncopation(self):
        time = np.arange(ANALYSIS_RATE * 12) / ANALYSIS_RATE
        pulse = np.mod(time, 60 / 123)
        audio = np.sin(2 * np.pi * 52 * pulse) * np.exp(-26 * pulse)
        offbeat = np.mod(time + 0.14, 60 / 151)
        audio += 0.44 * np.sin(2 * np.pi * 2200 * offbeat) * np.exp(-40 * offbeat)
        self.assertAlmostEqual(_bass_tempo(audio), 123, delta=1.2)

    def test_club_planning_preserves_requested_duration_and_uses_bass_handoffs(self):
        tracks = [track(f"club-{i}.wav", 122 + i % 4, "A minor", energy=i / 8) for i in range(8)]
        result = plan_mix("club", tracks, dict(bpm=124, duration=1680, peak_fraction=0.8))
        self.assertAlmostEqual(result["duration"], 1680, places=3)
        self.assertEqual(len(result["clips"]), 8)
        self.assertTrue(all(t["type"] == "beatmatched blend" for t in result["transitions"]))
        self.assertTrue(all(c.get("bass_out") > 0 for c in result["clips"][:-1]))

    def test_open_format_avoids_pitched_overlap_across_wide_tempo_and_key_gap(self):
        tracks = [track("first.wav", 124, "A minor"), track("second.wav", 86, "F# major")]
        result = plan_mix("open-format", tracks, dict(duration=240, keep_order=True, allow_pitch=False))
        join = result["transitions"][0]
        self.assertIn(join["type"], {"short cut", "downbeat cut"})
        self.assertEqual(join["overlap_seconds"], 0)

    def test_mashup_rejects_unusable_acapella(self):
        vocal, backing = track("vocal.wav", 124, "A minor"), track("backing.wav", 124, "A minor")
        vocal.update(stems={"vocals": "extracted.wav"}, stem_quality={"vocals": {"status": "unusable"}})
        backing.update(stems={"instrumental": "backing.wav"})
        with self.assertRaisesRegex(ValueError, "failed review"):
            plan_mix("mashup", [vocal, backing], {})

    def test_continuous_set_overlaps_each_weak_join_and_keeps_the_middle_song(self):
        tracks = [track(f"{i}.wav", 120, "D major", seconds=42) for i in range(3)]
        for item in tracks:
            item.update(grid_confidence=0, downbeats=[])
        plan = plan_mix("club", tracks, dict(keep_order=True, crossfade_cuts=True))
        clips = plan["clips"]
        self.assertEqual([c["track"] for c in clips], [0, 1, 2])
        for left, right, join in zip(clips, clips[1:], plan["transitions"]):
            self.assertEqual(join["type"], "short crossfade")
            self.assertAlmostEqual(join["at"], right["at"])
            self.assertAlmostEqual(left["at"] + left["duration"] - right["at"], 0.5)
            self.assertAlmostEqual(left["fade_out"], right["fade_in"])
        self.assertAlmostEqual(plan["duration"], 125)

    def test_fractional_tempo_origination_has_sample_exact_arrangement(self):
        plan = beat_plan(dict(bpm=123.5, key="F# minor", bars=16, loop_bars=4, seed=19, style="trance"))
        self.assertEqual(round(plan["duration"] * 48000), round(16 * 4 * 60 / 123.5 * 48000))
        self.assertEqual(sum(s["bars"] for s in plan["sections"]), 16)

    def test_render_accepts_increasing_timing_map_and_rejects_crossing_anchors(self):
        self.assertEqual(_map({"anchors": [[0.5, 0.6]]}, 48000, 48000), [(0, 0), (24000, 28800), (48000, 48000)])
        with self.assertRaisesRegex(ValueError, "increase"):
            _map({"anchors": [[0.5, 0.6], [0.75, 0.4]]}, 48000, 48000)

    def test_render_rejects_replaced_source_before_decoding(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "changed.wav"
            source.write_bytes(b"replacement")
            plan = {"tracks": [{"path": str(source), "sha256": "0" * 64, "duration": 8}]}
            with self.assertRaisesRegex(ValueError, "Source changed since planning"):
                _clip(plan, {"track": 0}, 0, Path(folder), {})


if __name__ == "__main__":
    unittest.main()
