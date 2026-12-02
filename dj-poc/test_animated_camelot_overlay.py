import math
import tkinter as tk
import unittest
from tkinter import ttk
from types import SimpleNamespace
from unittest.mock import patch

from animated_camelot_overlay import AnimatedCamelotWheel
from key_clash_meter import CAMELOT_POSITIONS, KeyReading, MeterResult, camelot_distance, camelot_position, is_compatible
from key_shift_advisor import advise


def result_for(vocal="D major", backing="F# major", low_confidence=()):
    first, second = (
        KeyReading(key, camelot_position(key), 0.30 if stem in low_confidence else 0.9)
        for stem, key in (("vocal", vocal), ("instrumental", backing))
    )
    if first.position is None or second.position is None:
        distance = compatible = None
    else:
        distance = camelot_distance(first.position, second.position)
        compatible = is_compatible(first.position, second.position)
    messages = ("Potential key clash.",) if compatible is False else ()
    messages += tuple(f"Low {stem} key confidence (0.30)." for stem in low_confidence)
    return advise(MeterResult((), first, second, second, 0.0, distance, compatible, low_confidence, messages))


class ReadOnlyFixture:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.callbacks = []

    def read_overlay_snapshot(self):
        return self.snapshot

    def subscribe(self, callback):
        self.callbacks.append(callback)
        return lambda: self.callbacks.remove(callback)

    def publish(self, snapshot):
        self.snapshot = snapshot
        for callback in tuple(self.callbacks):
            callback(snapshot)


class AnimatedCamelotWheelTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display unavailable: {error}")
        self.addCleanup(self.root.destroy)
        self.root.withdraw()
        self.now = 100.0
        clock = patch("animated_camelot_overlay.time", SimpleNamespace(monotonic=lambda: self.now))
        clock.start()
        self.addCleanup(clock.stop)
        self.result = result_for()
        self.hook = ReadOnlyFixture(self.result)
        read_only = SimpleNamespace(read_overlay_snapshot=self.hook.read_overlay_snapshot, subscribe=self.hook.subscribe)
        self.wheel = AnimatedCamelotWheel(self.root, read_only, duration_ms=600)
        self.wheel.pack()
        self.root.update_idletasks()
        self.canvas = self.wheel.canvas

    def pulse(self, seconds):
        # Advance the animation clock while Tk still delivers its real after callback.
        self.now += seconds
        pulse = tk.BooleanVar(self.root, False)
        self.root.after(55, pulse.set, True)
        self.root.wait_variable(pulse)

    def badge(self, rank):
        return next(item for item in self.canvas.find_withtag(f"option-{rank}") if self.canvas.type(item) == "oval")

    def center(self, item):
        x1, y1, x2, y2 = self.canvas.coords(item)
        return (x1 + x2) / 2, (y1 + y2) / 2

    def assert_in_sector(self, item, position):
        x, y = self.center(item)
        sector = set(self.canvas.find_withtag(f"sector-{position}"))
        self.assertTrue(sector.intersection(self.canvas.find_overlapping(x, y, x, y)), (item, position))

    def active_timers(self):
        return self.root.tk.splitlist(self.root.tk.call("after", "info"))

    def selected_ranks(self):
        selected = set(self.canvas.find_withtag("selected"))
        return {option.rank for option in self.result.options
                if selected.intersection(self.canvas.find_withtag(f"option-{option.rank}"))}

    def sector_fills(self):
        self.assertEqual(len([item for item in self.canvas.find_all()
                              if any(tag.startswith("sector-") for tag in self.canvas.gettags(item))]), 24)
        return {code: self.canvas.itemcget(f"sector-{code}", "fill") for code in CAMELOT_POSITIONS}

    def heatmap_reference(self):
        return self.wheel.heatmap_label.cget("text").splitlines()[0]

    def option_row(self, rank):
        return next(row for row in self.wheel.options_frame.winfo_children()
                    if row.cget("text").startswith(f"#{rank} "))

    def test_heatmap_colors_all_meter_sectors_by_comparison_and_distance(self):
        reference = next(option.target_position for option in self.result.options if option.stem == "vocal")
        self.assertEqual(self.heatmap_reference(), f"Instrumental positions vs selected vocal {reference}")
        by_distance = {}
        for code, fill in self.sector_fills().items():
            compatible = is_compatible(reference, code)
            distance = camelot_distance(reference, code)
            # At equal meter distances each family uses the same shade.
            self.assertEqual(by_distance.setdefault((compatible, distance), fill), fill)
            red, green, _ = self.canvas.winfo_rgb(fill)
            self.assertEqual(green > red, compatible, (code, fill))
        background = self.canvas.winfo_rgb(self.canvas.cget("background"))
        clashes = sorted((distance, math.dist(self.canvas.winfo_rgb(fill), background))
                         for (compatible, distance), fill in by_distance.items() if not compatible)
        self.assertGreater(len(clashes), 1)
        self.assertTrue(all(a[1] < b[1] for a, b in zip(clashes, clashes[1:])))

    def test_heatmap_selection_recolors_without_restarting_or_replacing_badges(self):
        self.root.attributes("-alpha", 0)
        self.root.deiconify()
        self.root.update()
        vocal = next(option for option in self.result.options if option.stem == "vocal" and option.semitones > 0)
        backing = next(option for option in self.result.options if option.stem == "instrumental" and option.semitones < 0)
        before = self.sector_fills()
        timers = self.active_timers()
        badges = {rank: (self.badge(rank), self.center(self.badge(rank)), self.canvas.itemcget(self.badge(rank), "fill"))
                   for rank in range(1, 5)}

        self.option_row(vocal.rank).invoke()
        self.assertEqual(self.heatmap_reference(), f"Instrumental positions vs selected vocal {vocal.target_position}")
        after_vocal = self.sector_fills()
        self.assertNotEqual(after_vocal, before)

        x, y = map(round, self.center(self.badge(backing.rank)))
        self.canvas.event_generate("<Motion>", x=x, y=y)
        self.canvas.event_generate("<Button-1>", x=x, y=y)
        self.assertEqual(self.heatmap_reference(), f"Vocal positions vs selected instrumental {backing.target_position}")
        self.assertNotEqual(self.sector_fills(), after_vocal)
        self.assertEqual(self.active_timers(), timers)
        for rank, (badge, point, color) in badges.items():
            self.assertEqual(self.badge(rank), badge)
            self.assertEqual(self.center(badge), point)
            self.assertEqual(self.canvas.itemcget(badge, "fill"), color)

    def test_heatmap_reference_falls_back_to_current_positions_then_neutral(self):
        backing = next(option for option in self.result.options if option.stem == "instrumental")
        self.option_row(backing.rank).invoke()
        self.hook.publish(result_for("A minor", "C major"))
        self.assertEqual(self.heatmap_reference(), "Vocal positions vs current instrumental 8B")
        self.assertFalse(self.canvas.find_withtag("option"))

        self.hook.publish(result_for("G major", None))
        self.assertEqual(self.heatmap_reference(), "Instrumental positions vs current vocal 9B")
        known_fills = self.sector_fills()

        self.hook.publish(result_for(None, None))
        self.assertEqual(self.heatmap_reference(), "Heatmap unavailable until a key is known.")
        neutral = {"A": "#293748", "B": "#28314B"}
        fills = self.sector_fills()
        self.assertNotEqual(fills, known_fills)
        self.assertEqual(fills, {code: neutral[code[-1]] for code in CAMELOT_POSITIONS})

    def test_markers_move_from_the_effective_source_to_the_published_targets(self):
        original_positions = {}
        for option in self.result.options:
            reading = self.result.meter.vocal if option.stem == "vocal" else self.result.meter.instrumental
            badge = self.badge(option.rank)
            self.assert_in_sector(badge, reading.position)
            original_positions[option.rank] = self.center(badge)

        self.pulse(0.3)
        middle = {option.rank: self.center(self.badge(option.rank)) for option in self.result.options}
        self.assertTrue(all(middle[rank] != point for rank, point in original_positions.items()))

        self.pulse(0.4)
        for option in self.result.options:
            badge = self.badge(option.rank)
            self.assert_in_sector(badge, option.target_position)
            self.assertNotEqual(self.center(badge), middle[option.rank])
        self.assertTrue(self.canvas.find_withtag("current-vocal"))
        self.assertTrue(self.canvas.find_withtag("current-instrumental"))

    def test_rerun_of_the_same_snapshot_cancels_the_inflight_animation(self):
        self.pulse(0.2)
        first_timers = set(self.active_timers())
        self.assertEqual(len(first_timers), 1)
        self.hook.publish(self.result)
        second_timers = set(self.active_timers())
        self.assertEqual(len(second_timers), 1)
        self.assertFalse(first_timers.intersection(second_timers))
        self.assertEqual(sum(self.canvas.type(item) == "oval" for item in self.canvas.find_withtag("option")), 4)
        for option in self.result.options:
            reading = self.result.meter.vocal if option.stem == "vocal" else self.result.meter.instrumental
            self.assert_in_sector(self.badge(option.rank), reading.position)
        self.pulse(0.7)
        self.assertFalse(self.active_timers())
        for option in self.result.options:
            self.assert_in_sector(self.badge(option.rank), option.target_position)

    def test_selection_is_local_and_independent_for_both_stems(self):
        self.pulse(0.7)
        rows = [widget for widget in self.wheel.options_frame.winfo_children() if isinstance(widget, ttk.Radiobutton)]
        self.assertEqual(len(rows), 4)
        for row, option in zip(rows, self.result.options, strict=True):
            label = row.cget("text")
            self.assertTrue(label.startswith(f"#{option.rank} "))
            self.assertIn(option.risk, label)
            self.assertIn(option.target_position, label)
        first_choices = {next(option.rank for option in self.result.options if option.stem == stem)
                         for stem in ("vocal", "instrumental")}
        self.assertEqual(self.selected_ranks(), first_choices)

        for row, option in zip(rows, self.result.options, strict=True):
            if option.rank in first_choices:
                continue
            row.invoke()
            self.assertIn(option.rank, self.selected_ranks())
            self.assertEqual(len(self.selected_ranks()), 2)
        last_choices = {option.rank for option in self.result.options} - first_choices
        self.assertEqual(self.selected_ranks(), last_choices)
        self.assertIs(self.hook.snapshot, self.result)
        self.hook.publish(self.result)
        self.pulse(0.7)
        self.assertEqual(self.selected_ranks(), last_choices)

    def test_a_low_confidence_input_mutes_both_stems_without_hiding_markers(self):
        self.pulse(0.7)
        swatches = {rank: self.canvas.itemcget(self.badge(rank), "fill") for rank in range(1, 5)}
        background = self.canvas.winfo_rgb(self.canvas.cget("background"))
        for stem in ("vocal", "instrumental"):
            with self.subTest(stem=stem):
                self.hook.publish(result_for(low_confidence=(stem,)))
                self.pulse(0.7)
                self.assertIn(f"Low {stem} key confidence (0.30).", self.wheel.status_label.cget("text"))
                for rank, swatch in swatches.items():
                    fill = self.canvas.winfo_rgb(self.canvas.itemcget(self.badge(rank), "fill"))
                    self.assertGreater(math.dist(fill, background), 0)
                    self.assertLess(math.dist(fill, background), math.dist(self.canvas.winfo_rgb(swatch), background))

    def test_edge_states_replace_previous_markers(self):
        self.hook.publish(result_for("A major", "C minor"))
        self.pulse(0.7)
        self.assertIn("No low-risk option exists.", self.wheel.status_label.cget("text"))
        self.assertEqual(len({self.center(self.badge(rank)) for rank in range(1, 5)}), 4)

        self.hook.publish(result_for("D major", "D major"))
        self.assertIn("Already compatible.", self.wheel.status_label.cget("text"))
        self.assertFalse(self.canvas.find_withtag("option"))
        self.assertFalse(self.active_timers())
        self.assertTrue(self.canvas.find_withtag("current-vocal"))
        self.assertTrue(self.canvas.find_withtag("current-instrumental"))

    def test_destroy_unsubscribes_and_cancels_the_native_timer(self):
        self.assertEqual(len(self.hook.callbacks), 1)
        scheduled = set(self.active_timers())
        self.assertTrue(scheduled)
        self.wheel.destroy()
        self.assertFalse(self.hook.callbacks)
        self.assertFalse(scheduled.intersection(self.active_timers()))
        self.hook.publish(self.result)
        self.root.update()


if __name__ == "__main__":
    unittest.main()
