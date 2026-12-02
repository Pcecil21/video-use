import tkinter as tk
import unittest
from tkinter import ttk

from camelot_wheel import AdvisorSnapshot, CamelotWheel, ShiftOption, cheapest_options


class CheapestOptionTests(unittest.TestCase):
    def test_highlight_smallest_move_in_each_direction_including_ties(self):
        options = (
            ShiftOption(1, "vocal", 4, "6A", "Clean"),
            ShiftOption(2, "instrumental", -3, "8A", "Moderate"),
            ShiftOption(3, "instrumental", 1, "5B", "Moderate"),
            ShiftOption(4, "vocal", -2, "8A", "Elevated"),
            ShiftOption(5, "vocal", 1, "5B", "Elevated"),
        )

        self.assertEqual(cheapest_options(options), {options[2], options[3], options[4]})
        self.assertEqual(cheapest_options(()), set())


class CamelotWheelTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display unavailable: {error}")
        self.addCleanup(self.root.destroy)
        self.root.withdraw()
        self.risk_colors = {"Clean": "#207690", "Moderate": "#b27111", "Elevated": "#ae4361"}
        self.wheel = CamelotWheel(
            self.root,
            positions=("1A", "2B", "5B", "8A"),
            risk_colors=self.risk_colors,
        )
        self.wheel.grid()

    def option_rows(self):
        return [
            str(label.cget("text"))
            for label in self.wheel.options_frame.winfo_children()
            if isinstance(label, ttk.Label) and str(label.cget("text")).startswith("#")
        ]

    def test_rank_order_badges_and_cheapest_flags_are_independent(self):
        options = (
            ShiftOption(3, "instrumental", 3, "5B", "Clean"),
            ShiftOption(1, "vocal", -1, "5B", "Moderate"),
            ShiftOption(4, "vocal", 2, "5B", "Elevated"),
            ShiftOption(2, "instrumental", -2, "5B", "Clean"),
        )
        self.wheel.show(AdvisorSnapshot("5B", "5B", options))
        self.root.update_idletasks()

        rows = self.option_rows()
        self.assertEqual([row.split(maxsplit=1)[0] for row in rows], ["#3", "#1", "#4", "#2"])
        for row, option in zip(rows, options, strict=True):
            self.assertIn(option.risk, row)
            self.assertIn(option.target_position, row)
            self.assertIn(f"{option.stem} {option.semitones:+d} st", row.casefold())

        canvas = self.wheel.canvas
        cheapest = set(canvas.find_withtag("cheapest"))
        badge_colors = {}
        for item in canvas.find_all():
            if canvas.type(item) == "oval":
                left, top, right, bottom = canvas.coords(item)
                center = (round((left + right) / 2, 3), round((top + bottom) / 2, 3))
                badge_colors[center] = canvas.itemcget(item, "fill")
        badge_locations = []
        for option in options:
            marker_items = canvas.find_withtag(f"option-{option.rank}")
            badge = next(item for item in marker_items if canvas.type(item) == "text")
            center = tuple(round(value, 3) for value in canvas.coords(badge))
            badge_locations.append(center)
            self.assertEqual(badge_colors[center], self.risk_colors[option.risk])
            self.assertEqual(bool(cheapest.intersection(marker_items)), option.rank in {1, 4})
        self.assertEqual(len(set(badge_locations)), len(options))
        self.assertTrue(canvas.find_withtag("current-vocal"))
        self.assertTrue(canvas.find_withtag("current-instrumental"))

    def test_redraw_replaces_marks_and_preserves_advisor_messages(self):
        conflicting = AdvisorSnapshot(
            "1A", "2B", (ShiftOption(1, "vocal", -1, "8A", "Elevated"),),
            ("No low-risk option exists.", "Low key-detection confidence."),
        )
        self.wheel.show(conflicting)
        self.root.update_idletasks()
        self.assertEqual(tuple(self.wheel.status_label.cget("text").splitlines()[1:]), conflicting.messages)
        self.assertTrue(self.wheel.canvas.find_withtag("option-1"))

        compatible = AdvisorSnapshot("8A", "8A", messages=("Already compatible.",))
        self.wheel.show(compatible)
        self.root.update_idletasks()
        self.assertEqual(tuple(self.wheel.status_label.cget("text").splitlines()[1:]), compatible.messages)
        self.assertFalse(self.wheel.canvas.find_withtag("option-1"))
        self.assertFalse(self.option_rows())
        self.assertTrue(self.wheel.canvas.find_withtag("current-vocal"))

        self.wheel.show(None)
        self.root.update_idletasks()
        self.assertFalse(self.wheel.canvas.find_withtag("current-vocal"))
        self.assertFalse(self.wheel.canvas.find_withtag("current-instrumental"))
        self.assertTrue(self.wheel.canvas.find_withtag("sector-8A"))

    def test_position_outside_meter_map_clears_previous_values(self):
        self.wheel.show(AdvisorSnapshot("1A", "2B"))
        self.assertTrue(self.wheel.canvas.find_withtag("current-vocal"))

        self.wheel.show(AdvisorSnapshot("1A", "2B", (ShiftOption(1, "vocal", -1, "12B", "Clean"),)))
        self.assertIn("12B", self.wheel.status_label.cget("text"))
        self.assertFalse(self.wheel.canvas.find_withtag("current-vocal"))
        self.assertFalse(self.wheel.canvas.find_withtag("option-1"))
        self.assertFalse(self.option_rows())


if __name__ == "__main__":
    unittest.main()
