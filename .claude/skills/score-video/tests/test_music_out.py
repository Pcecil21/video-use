import copy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from delivery import audit_music_outs
from media import SR, frame_sample
from planning import build
from spotting import Observation, spot
from sync_points import NO_OBSERVATION, align_music_outs, bind_music_outs


def region(first, last, music):
    return dict(
        first=first,
        last=last,
        music=music,
        observation="picture",
        purpose="hold",
        search="strings",
        alternative="",
        energy_in=0.4,
        energy_out=0.4,
        protect_speech=False,
    )


def hit(frame, window):
    return dict(
        frame=frame,
        window=window,
        evidence=[frame],
        kind="cut",
        hard=True,
        offset_frames=0,
        description="cut",
    )


def track(name):
    return dict(
        id=name,
        path=name,
        duration=4,
        loops=[],
        accents=[],
        grid_confidence=0,
        downbeats=[],
        beats=[],
        sections=[0.0],
        profile=[{"energy": 0.4}],
        windows=[dict(start=0, end=4, embedding=[1.0], voice=0.0, labels=["strings"])],
        lufs=-22,
    )


class MusicOutTests(unittest.TestCase):
    def test_observed_cut_and_editor_marks(self):
        scenes = []
        for start, end, music in [(0, 2, True), (2, 3, False), (3, 4, True)]:
            scene = region(start, end, music)
            scene["start"] = scene.pop("first")
            scene["end"] = scene.pop("last")
            scene["hits"] = []
            scenes.append(scene)
        scenes[0]["hits"] = [dict(start=2, end=2.12, kind="cut", description="cut out of opening")]
        scenes[1]["hits"] = [
            dict(start=2.04, end=2.08, kind="cut", description="same cut seen from the silent side"),
            dict(start=2.58, end=2.66, kind="cut", description="another cut in silence"),
        ]
        report = Observation.model_validate(dict(arc="hold, release, return", scenes=scenes))
        clock = dict(rate="24", frames=96, sha256="picture")
        with tempfile.TemporaryDirectory() as d:
            args = (
                clock,
                Path(d),
                [(0, 0, 4, report, "fixture")],
                dict(cuts=[49, 63], transients=[], speech=[]),
            )
            sheet = spot(*args, [], "fixture")
            self.assertEqual([r["first"] for r in sheet["regions"]], [0, 49, 72])
            self.assertEqual(
                [(h["frame"], h["musical_action"], h["hard"]) for h in sheet["hits"]],
                [(49, "music_out", True), (63, "attack", True)],
            )
            marker = dict(frame=49, description="editor mark")
            accented = spot(*args, [marker], "fixture")
            self.assertEqual(accented["hits"][-1]["musical_action"], "attack")
            self.assertEqual(accented["regions"][1]["first"], 48)
            stop = dict(marker, musical_action="music_out", offset_frames=3)
            shifted = spot(*args, [stop], "fixture")
            self.assertEqual(shifted["regions"][1]["first"], 52)
            self.assertEqual(shifted["hits"][-1]["frame"], 49)
            both = spot(*args, [dict(marker, offset_frames=3), stop], "fixture")
            self.assertEqual(
                [h["musical_action"] for h in both["hits"] if h["kind"] == "editor"],
                ["attack", "music_out"],
            )

    def test_ambiguous_events_and_unobserved_gaps_do_not_imply_a_stop(self):
        regions = [region(0, 47, True), region(47, 72, False), region(72, 96, True)]
        variants = [
            (regions, [hit(48, [46, 49]), hit(50, [47, 51])]),
            (regions, [dict(hit(48, [46, 49]), evidence=[47, 48], hard=False)]),
            (regions, [hit(60, [59, 61])]),
            (
                [regions[0], dict(regions[1], observation=NO_OBSERVATION), regions[2]],
                [hit(48, [47, 49])],
            ),
            ([region(0, 96, False)], [hit(1, [0, 2])]),
        ]
        for original, events in variants:
            with self.subTest(regions=original, events=events):
                working = copy.deepcopy(original)
                align_music_outs(working, events, 24)
                self.assertEqual(working, original)
                self.assertTrue(all(h["musical_action"] == "attack" for h in events))

    def test_planning_a_saved_sheet_preserves_hard_stops_locks_and_conflicting_attacks(self):
        clock = dict(
            sha256="picture",
            rate="24",
            frames=96,
            duration=4.0,
            start_frame=0,
            start_tc="00:00:00:00",
            drop_frame=False,
        )
        regions = [
            dict(region(0, 47, True), track_id="a"),
            region(47, 72, False),
            dict(region(72, 96, True), track_id="b"),
        ]
        sheet = dict(
            picture_hash="picture",
            origin="fixture",
            arc=["change"],
            speech=[],
            hits=[hit(48, [47, 50])],
            regions=regions,
        )
        with patch("planning.encode_text", return_value=np.ones((3, 1))):
            plan = build(clock, sheet, [track("a"), track("b")])
            silent = plan["cues"][1]
            self.assertEqual(
                (plan["status"], silent["first"], silent["transition"]["type"]),
                ("planned", 48, "music_out"),
            )
            self.assertEqual(
                (silent["bindings"][0]["hard"], silent["bindings"][0]["error_frames"]), (True, 0)
            )
            self.assertEqual(sheet["regions"][1]["first"], 47)
            self.assertNotIn("musical_action", sheet["hits"][0])
            regions[1]["lock_bounds"] = True
            locked = build(clock, sheet, [track("a"), track("b")])
            self.assertEqual(
                (locked["status"], locked["cues"][1]["bindings"][0]["error_frames"]), ("draft", -1)
            )
            regions[1]["lock_bounds"] = False
            sheet["hits"].append(dict(hit(48, [48, 48]), kind="editor", musical_action="attack"))
            conflict = build(clock, sheet, [track("a"), track("b")])
            self.assertEqual(conflict["status"], "draft")
            self.assertEqual(
                {h["musical_action"] for h in conflict["cues"][1]["bindings"]}, {"attack", "music_out"}
            )

    def test_final_pcm_from_fractional_frame_stop_to_music_reentry(self):
        clock = dict(rate="30000/1001", frames=8, start_frame=107892)
        cues = [
            dict(id="opening", first=0, last=3, track="a", bindings=[]),
            dict(
                id="quiet",
                first=3,
                last=5,
                track=None,
                bindings=[dict(hit(2, [2, 2]), musical_action="music_out", offset_frames=1)],
            ),
            dict(id="still quiet", first=5, last=6, track=None, bindings=[]),
            dict(id="return", first=6, last=8, track="b", bindings=[]),
        ]
        bind_music_outs(cues[1], cues[0])
        cut, resume, total = [frame_sample(f, clock) for f in (3, 6, 8)]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "master.wav"
            samples = np.zeros((total, 2), dtype="float32")
            samples[:cut, 1] = 0.1
            samples[resume:, 0] = 0.2

            def check():
                sf.write(path, samples, SR, subtype="PCM_24")
                return audit_music_outs(cues, path, clock)[0]

            clean = check()
            self.assertTrue(clean["verified"])
            self.assertEqual((clean["sample"], clean["silence_samples_checked"]), (cut, resume - cut))
            samples[resume - 1, 0] = 1 / 8388608
            leaked = check()
            self.assertFalse(leaked["verified"])
            self.assertEqual(leaked["nonzero_channel_values"], 1)
            samples[resume - 1, 0] = 0
            samples[frame_sample(2, clock) : cut, 1] = 1 / 8388608
            self.assertFalse(check()["verified"])
            cues[0]["track"] = None
            bind_music_outs(cues[1], cues[0])
            self.assertIsNone(check()["planned_frame"])
            self.assertFalse(check()["verified"])


if __name__ == "__main__":
    unittest.main()
