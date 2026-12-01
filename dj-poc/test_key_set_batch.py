import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from key_set_batch import failure_reason, load_cues, make_transitions, start_transition


class KeySetBatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "new set"
        self.songs = [self.root / name for name in ("one.wav", "song two.mp3", "third.flac")]
        for song in self.songs:
            song.touch()

    def test_plans_each_adjacent_pair_in_order_without_creating_outputs(self):
        transitions = make_transitions(self.songs, self.output)

        self.assertEqual(
            [(row.index, row.outgoing, row.incoming) for row in transitions],
            [(1, self.songs[0], self.songs[1]), (2, self.songs[1], self.songs[2])],
        )
        self.assertEqual(transitions[1].report, self.output / "transition-002" / "report.json")
        self.assertEqual(transitions[1].log, self.output / "transition-002.log")
        self.assertFalse(self.output.exists())

    def test_rejects_missing_songs_adjacent_duplicates_and_occupied_output(self):
        with self.assertRaisesRegex(ValueError, "at least two"):
            make_transitions(self.songs[:1], self.output)
        with self.assertRaisesRegex(ValueError, "Transition 1 needs two different songs"):
            make_transitions([self.songs[0], self.songs[0]], self.output)
        with self.assertRaisesRegex(ValueError, "Song file was not found"):
            make_transitions([self.songs[0], self.root / "missing.wav"], self.output)

        self.output.mkdir()
        self.assertEqual(len(make_transitions(self.songs, self.output)), 2)
        (self.output / "transition-001.log").touch()
        with self.assertRaisesRegex(ValueError, "new or empty output"):
            make_transitions(self.songs, self.output)

    def test_loads_documented_timing_cues_as_separate_argv_elements(self):
        path = self.root / "cues.json"
        path.write_text(
            json.dumps({"2": {"bpm1": 98.5, "phrase2": 0, "meter": 4, "window1": [5, 35]}}),
            encoding="utf-8-sig",
        )
        self.assertEqual(
            load_cues(path, 2),
            {2: ("--bpm1", "98.5", "--phrase2", "0.0", "--meter", "4", "--window1", "5.0", "35.0")},
        )
        self.assertEqual(load_cues(None, 2), {})

    def test_rejects_unsafe_or_invalid_cues(self):
        path = self.root / "cues.json"
        for invalid in (
            {"0": {}}, {"3": {}}, {"01": {}}, {"1": []},
            {"1": {"out": "other directory"}}, {"1": {"bpm2": "90 --out other"}},
            {"1": {"bpm2": 0}}, {"1": {"bpm2": float("nan")}}, {"1": {"phrase1": -1}},
            {"1": {"meter": True}}, {"1": {"meter": 13}}, {"1": {"window1": [0, 0.5]}},
        ):
            with self.subTest(invalid=invalid):
                path.write_text(json.dumps(invalid), encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_cues(path, 2)

    def test_starts_existing_pipeline_in_a_direct_child_with_a_fresh_log(self):
        first = make_transitions(self.songs, self.output)[0]
        self.output.mkdir()
        with patch.dict(os.environ, {"DJ_POC_RUBBERBAND": "user-configured.exe"}), patch(
            "key_set_batch.subprocess.Popen"
        ) as launch:
            self.assertIs(start_transition(first, ("--bpm2", "80.0")), launch.return_value)

        argv = launch.call_args.args[0]
        self.assertTrue(argv[3].endswith("stem_blend.py"))
        self.assertEqual(
            argv[4:],
            [str(first.outgoing), str(first.incoming), "--out", str(first.report.parent), "--bpm2", "80.0"],
        )
        self.assertEqual(launch.call_args.kwargs["env"]["DJ_POC_RUBBERBAND"], "user-configured.exe")
        self.assertIs(launch.call_args.kwargs["stdout"].closed, True)
        self.assertTrue(first.log.is_file())
        self.assertFalse(first.report.parent.exists())

    def test_finds_the_existing_windows_rubberband_bundle(self):
        first = make_transitions(self.songs, self.output)[0]
        self.output.mkdir()
        bundled = (
            self.root / "dj-poc" / "tools" / "rubberband-4.0.0"
            / "rubberband-4.0.0-gpl-executable-windows" / "rubberband-r3.exe"
        )
        bundled.parent.mkdir(parents=True)
        bundled.touch()
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.root), "DJ_POC_RUBBERBAND": ""}), patch(
            "key_set_batch.subprocess.Popen"
        ) as launch:
            start_transition(first)

        self.assertEqual(launch.call_args.kwargs["env"]["DJ_POC_RUBBERBAND"], str(bundled))

    def test_failure_reason_prefers_the_saved_report_and_uses_the_log_as_fallback(self):
        first = make_transitions(self.songs, self.output)[0]
        self.assertIn("code 2", failure_reason(first, 2))
        first.report.parent.mkdir(parents=True)
        first.log.write_text("Started\nError from Audio Blend\n\n", encoding="utf-8")
        self.assertEqual(failure_reason(first, 2), "Error from Audio Blend")
        first.report.write_text(json.dumps({"reason": "Confirm the phrase start."}), encoding="utf-8")
        self.assertEqual(failure_reason(first, 2), "Confirm the phrase start.")


if __name__ == "__main__":
    unittest.main()
