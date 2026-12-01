import json
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from key_clash_meter import read_report
from key_set_app import KeySetWindow
from key_shift_advisor import advise


class KeySetWindowTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display unavailable: {error}")
        self.addCleanup(self.root.destroy)
        self.root.withdraw()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.window = KeySetWindow(self.root)
        self.window.pack(fill="both", expand=True)
        self.root.update_idletasks()

    def report(self, name, outgoing, incoming, incoming_key):
        path = self.directory / name
        path.write_text(json.dumps({
            "status": "rendered",
            "sources": [str(self.directory / outgoing), str(self.directory / incoming)],
            "overlap_keys": {
                "outgoing_vocal": {"key": "D major", "key_confidence": 0.91},
                "incoming_instrumental": {"key": incoming_key, "key_confidence": 0.86},
            },
            "plan": {"pitch_shift_semitones": 0},
        }), encoding="utf-8")
        return path

    def select(self, row):
        self.window.transition_list.selection_set(str(row))
        self.window.select_transition()
        self.root.update_idletasks()

    def marker_count(self):
        return len(self.window.wheel.canvas.find_withtag("badge"))

    def wait_until(self, predicate):
        finished = tk.BooleanVar(self.root, False)
        deadline = time.monotonic() + 3

        def check():
            if predicate() or time.monotonic() >= deadline:
                finished.set(True)
            else:
                self.root.after(20, check)

        self.root.after(0, check)
        self.root.wait_variable(finished)
        self.assertTrue(predicate())

    def test_select_each_adjacent_transition_from_one_three_song_set(self):
        first = self.report("first.json", "Song A.wav", "Song B.wav", "D major")
        second = self.report("second.json", "Song B.wav", "Song C.wav", "F# major")
        self.window.add_reports((first, second))
        self.assertEqual([song.name for song in self.window._songs], ["Song A.wav", "Song B.wav", "Song C.wav"])
        table = self.window.transition_list
        self.assertEqual(table.get_children(), ("1", "2"))
        for row, names in (("1", ("Song A", "Song B")), ("2", ("Song B", "Song C"))):
            displayed = " ".join(str(value) for value in table.item(row, "values"))
            for name in names:
                self.assertIn(name, displayed)

        self.select(1)
        self.assertIn("Already compatible.", self.window.wheel.status_label.cget("text"))
        self.assertEqual(self.marker_count(), 0)

        self.select(2)
        self.assertIn("Potential key clash.", self.window.wheel.status_label.cget("text"))
        options = advise(read_report(second)).options
        labels = [button.cget("text") for button in self.window.wheel.options_frame.winfo_children()]
        self.assertEqual(len(options), 4)
        self.assertEqual(self.marker_count(), len(options))
        for label, option in zip(labels, options, strict=True):
            self.assertTrue(label.startswith(f"#{option.rank} "))
            self.assertIn(option.target_position, label)
            self.assertIn(option.risk, label)

        self.select(1)
        self.assertEqual(self.marker_count(), 0)
        self.assertIn("Already compatible.", self.window.wheel.status_label.cget("text"))

    def test_unusable_report_preserves_both_ready_transitions(self):
        first = self.report("first.json", "Song A.wav", "Song B.wav", "D major")
        bad = self.directory / "bad.json"
        bad.write_text("{}", encoding="utf-8")
        second = self.report("second.json", "Song B.wav", "Song C.wav", "F# major")
        self.window.add_reports((first, bad, second))
        self.assertEqual(self.window.transition_list.get_children(), ("1", "2", "3"))

        self.select(2)
        self.assertIn("overlap key estimates", self.window.details.cget("text"))
        if self.window.wheel.winfo_manager():
            self.assertEqual(self.marker_count(), 0)

        self.select(3)
        self.assertEqual(self.marker_count(), 4)
        self.assertIn("Potential key clash.", self.window.wheel.status_label.cget("text"))
        self.select(1)
        self.assertIn("Already compatible.", self.window.wheel.status_label.cget("text"))

    def test_continuous_render_stops_if_the_plan_omits_a_song(self):
        songs = tuple((self.directory / f"{letter}.wav").resolve() for letter in "ABC")
        plan = {"tracks": [{"path": str(song)} for song in songs],
                "clips": [{"track": 0}, {"track": 2}]}
        (self.directory / "mix-plan.json").write_text(json.dumps(plan), encoding="utf-8")
        self.window._mix_process = Mock()
        self.window._mix_process.poll.return_value = 0
        with patch.object(self.window, "_mix_stage") as launch:
            self.window._poll_mix(self.directory, songs, "plan")
            launch.assert_not_called()
        self.assertIn("every song", self.window.status.cget("text"))
        self.assertEqual(self.marker_count(), 0)

    def test_batch_starts_next_adjacent_pair_after_a_failure(self):
        songs = tuple(self.directory / f"Song {letter}.wav" for letter in "ABC")
        for song in songs:
            song.touch()
        jobs = [Mock(), Mock()]
        for job in jobs:
            job.poll.return_value = None
        launched = []
        reason = "No reliable phrase start was found."

        def launch(transition, cue_args=()):
            launched.append((transition.outgoing, transition.incoming))
            transition.report.parent.mkdir(parents=True)
            if transition.index == 1:
                transition.report.write_text(json.dumps({"status": "blocked", "reason": reason}), encoding="utf-8")
            else:
                self.report(transition.report, "Song B.wav", "Song C.wav", "F# major")
            return jobs[transition.index - 1]

        with patch("key_set_app.start_transition", side_effect=launch):
            self.window.start_batch(songs, self.directory / "set")
            self.wait_until(lambda: len(launched) == 1)
            self.assertEqual(launched, [songs[:2]])
            jobs[0].poll.return_value = 2
            self.wait_until(lambda: len(launched) == 2)
            self.assertEqual(launched, [songs[:2], songs[1:]])

            self.select(1)
            self.assertIn(reason, self.window.details.cget("text"))
            self.select(2)
            jobs[1].poll.return_value = 0
            self.wait_until(lambda: self.marker_count() == 4)
            self.assertIn("Potential key clash.", self.window.wheel.status_label.cget("text"))


if __name__ == "__main__":
    unittest.main()
