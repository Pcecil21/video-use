import json
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk

from key_clash_app import KeyClashWindow
from key_clash_meter import read_report
from key_shift_advisor import advise


class KeyClashWindowTests(unittest.TestCase):
    def setUp(self):
        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display unavailable: {error}")
        self.addCleanup(root.destroy)
        root.withdraw()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "report.json"
        self.write_report("E major", confidence=0.2, shift=2)
        self.window = KeyClashWindow(root, self.path)
        self.window.pack(fill="both", expand=True)
        root.update_idletasks()

    def write_report(self, incoming_key, *, confidence, shift):
        self.path.write_text(json.dumps({
            "sources": ["vocal.wav", "instrumental.wav"],
            "overlap_keys": {
                "outgoing_vocal": {"key": "D major", "key_confidence": 0.92},
                "incoming_instrumental": {"key": incoming_key, "key_confidence": confidence},
            },
            "plan": {"pitch_shift_semitones": shift},
        }), encoding="utf-8")

    def option_rows(self):
        return [str(child.cget("text")) for child in self.window.wheel.options_frame.winfo_children()
                if isinstance(child, ttk.Label) and str(child.cget("text")).startswith("#")]

    def assert_marker_inside_slot(self, tag, position):
        canvas = self.window.wheel.canvas
        badge = next(item for item in canvas.find_withtag(tag) if canvas.type(item) == "text")
        x, y = canvas.coords(badge)
        sector = canvas.find_withtag(f"sector-{position}")
        self.assertTrue(set(sector).intersection(canvas.find_overlapping(x, y, x, y)), (tag, position))

    def test_clash_draws_the_advisors_four_ranked_options_beside_meter(self):
        advice = advise(read_report(self.path))
        self.assertEqual(len(advice.options), 4)
        self.assertTrue(advice.no_low_risk_option)
        meter = self.window.readings_label.master
        wheel = self.window.wheel
        self.assertIs(wheel.master, meter.master)
        self.assertEqual(wheel.grid_info()["row"], meter.grid_info()["row"])
        self.assertGreater(wheel.grid_info()["column"], meter.grid_info()["column"])

        readings = self.window.readings_label.cget("text")
        self.assertIn("Vocal  D major  ·  10B", readings)
        self.assertIn("Instrumental detected  E major  ·  12B", readings)
        self.assertIn("Instrumental at handoff  F# major  ·  2B", readings)
        self.assertIn("Blend pitch offset  +2 st", readings)
        self.assertEqual(tuple(self.window.message_label.cget("text").splitlines()), advice.messages)
        self.assertEqual(tuple(wheel.status_label.cget("text").splitlines()[1:]), advice.messages)

        self.assert_marker_inside_slot("current-vocal", advice.meter.vocal.position)
        self.assert_marker_inside_slot("current-instrumental", advice.meter.instrumental.position)
        for row, option in zip(self.option_rows(), advice.options, strict=True):
            self.assertTrue(row.startswith(f"#{option.rank} "))
            self.assertIn(f"{option.stem} {option.semitones:+d} st", row.casefold())
            self.assertIn(f"{option.target_key} ({option.target_position})", row)
            self.assertIn(option.risk, row)
            self.assert_marker_inside_slot(f"option-{option.rank}", option.target_position)

    def test_rerun_replaces_clash_with_compatible_then_unknown_result(self):
        wheel = self.window.wheel
        self.assertTrue(wheel.canvas.find_withtag("option-1"))

        self.write_report("D major", confidence=0.9, shift=0)
        self.window.rerun()
        self.assertEqual(self.window.message_label.cget("text"), "Already compatible.")
        self.assertEqual(wheel.status_label.cget("text").splitlines()[1:], ["Already compatible."])
        self.assertFalse(self.option_rows())
        self.assertFalse(wheel.canvas.find_withtag("option-1"))
        self.assert_marker_inside_slot("current-instrumental", "10B")

        self.write_report(None, confidence=0.14, shift=0)
        self.window.rerun()
        messages = self.window.message_label.cget("text").splitlines()
        self.assertIn("The instrumental key was unresolved in the overlap.", messages)
        self.assertIn("Low instrumental key confidence (0.14).", messages)
        self.assertEqual(wheel.status_label.cget("text").splitlines()[1:], messages)
        self.assertTrue(wheel.canvas.find_withtag("current-vocal"))
        self.assertFalse(wheel.canvas.find_withtag("current-instrumental"))
        self.assertFalse(self.option_rows())

    def test_invalid_reload_removes_prior_markers_and_readings(self):
        self.assertTrue(self.option_rows())
        self.path.write_text("{}", encoding="utf-8")
        self.window.rerun()

        self.assertIn("overlap key estimates", self.window.message_label.cget("text"))
        self.assertEqual(self.window.readings_label.cget("text"), "")
        self.assertFalse(self.window.wheel.canvas.find_withtag("current-vocal"))
        self.assertFalse(self.window.wheel.canvas.find_withtag("current-instrumental"))
        self.assertFalse(self.option_rows())


if __name__ == "__main__":
    unittest.main()
