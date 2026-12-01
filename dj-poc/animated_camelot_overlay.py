"""Tkinter animation of immutable Key Shift Advisor results."""

from __future__ import annotations

import math
import time
import tkinter as tk
from collections import defaultdict, namedtuple
from tkinter import ttk

from key_clash_meter import CAMELOT_POSITIONS, camelot_distance, is_compatible

_BG = "#151D2A"
_TEXT = "#F3F5FA"
_SELECTED = "#FFF1AC"
_STEMS = {"vocal": ("V", "Vocal", "#8ADAF4"), "instrumental": ("I", "Instrumental", "#CDBBFF")}
_RISK = {"Low": "#77D9AD", "Moderate": "#F2C66D", "High": "#F29BA7"}
_NEUTRAL_SECTOR = {"A": "#293748", "B": "#28314B"}
_COMPATIBLE_SECTOR = "#77D9AD"
_CLASH_SECTOR = "#EB7F78"


def blend_color(color: str, background: str, strength: float) -> str:
    channels = []
    for index in (1, 3, 5):
        fg = int(color[index:index + 2], 16)
        bg = int(background[index:index + 2], 16)
        channels.append(round(bg + (fg - bg) * strength))
    return "#{:02x}{:02x}{:02x}".format(*channels)


class AnimatedCamelotWheel(ttk.Frame):
    """Mount beside the meter. The host publishes on the Tk main thread."""

    def __init__(self, parent, advisor, *, duration_ms: int = 720, size: int = 420):
        if duration_ms <= 0 or size <= 0:
            raise ValueError("Animation duration and canvas size must be positive.")
        super().__init__(parent, padding=10)
        self._duration = duration_ms / 1000
        self._size = size
        self._after_id = None
        self._unsubscribe = None
        self._progress = 1.0
        self._sources = {}
        self._ranked_options = ()
        self._faded = False
        self._selections = {stem: tk.IntVar(self, 0) for stem in _STEMS}
        self._directions = {}
        self._heatmap_stem = "vocal"

        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        ttk.Label(self, text="Camelot wheel", font=("Segoe UI", 13, "bold")).grid(row=0, column=0, sticky="w")
        self.status_label = ttk.Label(self, wraplength=size, justify="left")
        self.status_label.grid(row=1, column=0, sticky="ew", pady=(4, 6))
        self.canvas = tk.Canvas(self, width=size, height=size, background=_BG, highlightthickness=0)
        self.canvas.grid(row=2, column=0, sticky="nsew")
        self.canvas.bind("<Configure>", self._layout)
        self.canvas.bind("<Button-1>", self._click_marker)

        legend = ttk.Frame(self)
        legend.grid(row=3, column=0, sticky="w", pady=(6, 3))
        ttk.Label(legend, text="V  Vocal    I  Instrumental    Gold outline  Selected").grid(
            row=0, column=0, columnspan=3, sticky="w",
        )
        for column, (risk, color) in enumerate(_RISK.items()):
            tk.Label(legend, text=f"{risk} risk", bg=color, fg=_BG, padx=6).grid(
                row=1, column=column, sticky="w", padx=(0, 5), pady=3,
            )
        self.heatmap_label = ttk.Label(legend, wraplength=size, justify="left")
        self.heatmap_label.grid(row=2, column=0, columnspan=3, sticky="w")
        self.options_frame = ttk.Frame(self)
        self.options_frame.grid(row=4, column=0, sticky="ew")

        self._unsubscribe = advisor.subscribe(self._publish)
        self._publish(advisor.read_overlay_snapshot())

    def _cancel(self):
        if self._after_id is not None:
            self.after_cancel(self._after_id)
            self._after_id = None

    def destroy(self):
        self._cancel()
        if self._unsubscribe is not None:
            self._unsubscribe()
        super().destroy()

    def _publish(self, snapshot):
        self._cancel()
        for child in self.options_frame.winfo_children():
            child.destroy()

        self._sources = {}
        self._ranked_options = ()
        self._faded = False
        messages = ["Waiting for advisor results."]
        if snapshot is not None:
            self._sources = {"vocal": snapshot.meter.vocal.position,
                             "instrumental": snapshot.meter.instrumental.position}
            self._ranked_options = snapshot.options
            self._faded = bool(snapshot.meter.low_confidence)
            messages = [f"Vocal {self._sources['vocal'] or 'unknown'}   ·   "
                        f"Swapped instrumental {self._sources['instrumental'] or 'unknown'}", *snapshot.messages]
            for flag, text in ((snapshot.already_compatible, "Already compatible."),
                               (snapshot.no_low_risk_option, "No low-risk option exists.")):
                if flag and text not in messages:
                    messages.append(text)
            if self._ranked_options and self._faded:
                messages.append("Faded markers depend on a low-confidence key estimate.")
        self.status_label.configure(text="\n".join(messages))

        for stem, variable in self._selections.items():
            options = [option for option in self._ranked_options if option.stem == stem]
            # Keep the local direction across reruns, even if the advisor changes its rank.
            previous = self._directions.get(stem)
            preferred = next((option for option in options if (option.semitones > 0) == previous),
                             options[0] if options else None)
            variable.set(preferred.rank if preferred else 0)
        self._directions = {}
        for row, option in enumerate(self._ranked_options):
            _, stem_name, _ = _STEMS[option.stem]
            label = (f"#{option.rank}  {stem_name} {option.semitones:+d} st → "
                     f"{option.target_key} ({option.target_position})  ·  {option.risk}")
            button = ttk.Radiobutton(self.options_frame, text=label,
                                     variable=self._selections[option.stem], value=option.rank,
                                     command=lambda stem=option.stem: self._selection_changed(stem))
            button.grid(row=row, column=0, sticky="w")
        self._remember_directions()

        self._progress = 0.0 if self._ranked_options else 1.0
        self._layout()
        if self._moving:
            self._started = time.monotonic()
            self._after_id = self.after(16, self._tick)

    def _remember_directions(self):
        for option in self._ranked_options:
            if self._selections[option.stem].get() == option.rank:
                self._directions[option.stem] = option.semitones > 0

    def _selection_changed(self, stem):
        self._heatmap_stem = stem
        self._remember_directions()
        self._recolor_heatmap()
        self._paint()

    def _click_marker(self, _event):
        tags = self.canvas.gettags("current")
        for option in self._ranked_options:
            if f"option-{option.rank}" in tags:
                self._selections[option.stem].set(option.rank)
                self._selection_changed(option.stem)
                break

    def _recolor_heatmap(self):
        # Preview the other stem in each sector against the last selected stem.
        active = self._heatmap_stem
        alternate = "instrumental" if active == "vocal" else "vocal"
        for stem, other in ((active, alternate), (alternate, active)):
            selected_rank = self._selections[stem].get()
            target = next((option.target_position for option in self._ranked_options
                           if option.stem == stem and option.rank == selected_rank), None)
            shifted = target in CAMELOT_POSITIONS
            reference = target if shifted else self._sources.get(stem)
            if reference in CAMELOT_POSITIONS:
                break
        else:
            self.heatmap_label.configure(text="Heatmap unavailable until a key is known.")
            for code in CAMELOT_POSITIONS:
                self.canvas.itemconfigure(f"sector-{code}", fill=_NEUTRAL_SECTOR[code[-1]])
            return

        distances = {code: camelot_distance(reference, code) for code in CAMELOT_POSITIONS}
        farthest = max(distances.values()) or 1
        for code, distance in distances.items():
            color = _COMPATIBLE_SECTOR if is_compatible(reference, code) else _CLASH_SECTOR
            # Rescale the meter's distance for visual contrast only.
            strength = 0.20 + 0.44 * distance / farthest
            self.canvas.itemconfigure(f"sector-{code}", fill=blend_color(color, _BG, strength))

        basis = "selected" if shifted else "current"
        self.heatmap_label.configure(
            text=f"{_STEMS[other][1]} positions vs {basis} {stem} {reference}\n"
                 "Teal compatible    ·    Brighter coral stronger clash",
        )

    def _layout(self, _event=None):
        canvas = self.canvas
        canvas.delete("all")
        width, height = canvas.winfo_width(), canvas.winfo_height()
        cx = (width if width > 1 else self._size) / 2
        cy = (height if height > 1 else self._size) / 2
        radius = max(1, min(cx, cy) - 10)
        scale = min(1.0, radius / 200)

        def point(angle, distance):
            return cx + math.cos(angle) * distance, cy + math.sin(angle) * distance

        cells = {}
        for code in CAMELOT_POSITIONS:
            # The slot code determines geometry. Key lookup stays in the meter.
            angle = int(code[:-1]) * math.tau / 12 - math.pi / 2
            low, high = (0.40, 0.69) if code.endswith("A") else (0.70, 1.0)
            cells[code] = (angle, low)
            angles = [angle + index * math.pi / 60 for index in range(-5, 6)]
            polygon = [point(a, radius * high) for a in angles]
            polygon.extend(point(a, radius * low) for a in reversed(angles))
            canvas.create_polygon(*[n for pair in polygon for n in pair],
                                  outline="#52607B", tags=(f"sector-{code}",))
            canvas.create_text(*point(angle, radius * (low + 0.055)), text=code, fill=_TEXT,
                               font=("Segoe UI", max(6, round(9 * scale)), "bold"))
        self._recolor_heatmap()

        # Separate simultaneous markers within a slot, including tied destinations.
        slot_members = defaultdict(list)
        for stem, code in self._sources.items():
            if code in cells:
                slot_members[code].append(stem)
        available = []
        for option in self._ranked_options:
            source = self._sources.get(option.stem)
            target = option.target_position
            if source in cells and target in cells:
                available.append((option, source, target))
                for code in dict.fromkeys((source, target)):
                    slot_members[code].append(option.rank)
        points = {}
        for code, members in slot_members.items():
            angle, low = cells[code]
            for index, member in enumerate(members):
                row, column = divmod(index, 3)
                count = min(3, len(members) - row * 3)
                slot_angle = angle + (column - (count - 1) / 2) * 0.19
                points[code, member] = point(slot_angle, radius * (low + 0.153 + row * 0.094))

        self._badge_size = (10 * scale, 8 * scale)
        font = ("Segoe UI", max(5, round(7 * scale)), "bold")
        for stem, code in self._sources.items():
            if (code, stem) in points:
                x, y = points[code, stem]
                letter, _, color = _STEMS[stem]
                w, h = self._badge_size
                canvas.create_oval(x - w, y - h, x + w, y + h, fill=color, outline=_BG,
                                   tags=(f"current-{stem}",))
                canvas.create_text(x, y, text=letter, fill=_BG, font=font, tags=(f"current-{stem}",))

        self._moving = []
        for option, source, target in available:
            tag = f"option-{option.rank}"
            oval = canvas.create_oval(0, 0, 0, 0, tags=("option", "badge", tag))
            arrow = "↑" if option.semitones > 0 else "↓"
            label = canvas.create_text(0, 0, text=f"{option.rank}{_STEMS[option.stem][0]}{arrow}",
                                       font=font, tags=("option", tag))
            self._moving.append((option, points[source, option.rank], points[target, option.rank], oval, label))
        self._paint()

    def _tick(self):
        self._after_id = None
        self._progress = min(1.0, (time.monotonic() - self._started) / self._duration)
        self._paint()
        if self._progress < 1.0:
            self._after_id = self.after(16, self._tick)

    def _paint(self):
        progress = self._progress
        eased = progress * progress * (3 - 2 * progress)
        strength = 1 - 0.52 * progress if self._faded else 1.0
        w, h = self._badge_size
        for index, (option, start, end, oval, label) in enumerate(self._moving):
            dx, dy = end[0] - start[0], end[1] - start[1]
            # Separate trajectories gently. The arrow gives the signed shift.
            bend = (0.17 if index % 2 == 0 else -0.17) * math.sin(math.pi * eased)
            x = start[0] + dx * eased - dy * bend
            y = start[1] + dy * eased + dx * bend
            selected = self._selections[option.stem].get() == option.rank
            self.canvas.coords(oval, x - w, y - h, x + w, y + h)
            self.canvas.coords(label, x, y)
            color = _RISK.get(option.risk, "#BCC5D4")
            fill = blend_color(color, _BG, strength)
            self.canvas.itemconfigure(oval, fill=fill, outline=_SELECTED if selected else _BG,
                                      width=3 if selected else 1)
            self.canvas.itemconfigure(label, fill=_TEXT if strength < 0.72 else _BG)
            if selected:
                self.canvas.addtag_withtag("selected", oval)
            else:
                self.canvas.dtag(oval, "selected")


def _demo():
    from key_clash_meter import KeyReading, MeterResult, camelot_position

    # Match the public hook record shape without importing the advisor.
    SampleAdvice = namedtuple("SampleAdvice", "meter options already_compatible no_low_risk_option messages")
    SampleOption = namedtuple("SampleOption", "rank stem semitones target_key target_position risk")

    class SampleHook:
        result = None
        listener = None

        def read_overlay_snapshot(self):
            return self.result

        def subscribe(self, callback):
            self.listener = callback
            return lambda: setattr(self, "listener", None)

        def publish(self, result):
            self.result = result
            if self.listener is not None:
                self.listener(result)

    def reading(key, confidence):
        return KeyReading(key, camelot_position(key), confidence)

    hook = SampleHook()
    root = tk.Tk()
    root.title("Camelot shift animation · Sample data")
    root.minsize(450, 600)
    toolbar = ttk.Frame(root, padding=(10, 8))
    toolbar.pack(fill="x")
    states = ("Ranked shifts", "Low confidence", "No low-risk option", "Already compatible")
    picker = ttk.Combobox(toolbar, values=states, state="readonly", width=20)
    picker.current(0)
    picker.pack(side="left", padx=(0, 6))

    def replay(_event=None):
        state = picker.get()
        compatible = state == "Already compatible"
        low_confidence = state == "Low confidence"
        high_risk = state == "No low-risk option"
        vocal = reading("A major" if high_risk else "D major", 0.30 if low_confidence else 0.80)
        backing = reading("C minor" if high_risk else "G major" if compatible else "F# major", 0.85)
        warnings = ("Low vocal key confidence (0.30).",) if low_confidence else ()
        if not compatible:
            warnings += ("Potential key clash.",)
        meter = MeterResult(("Sample vocal.wav", "Sample instrumental.wav"), vocal, backing, backing, 0.0,
                            camelot_distance(vocal.position, backing.position), compatible,
                            ("vocal",) if low_confidence else (), warnings)
        messages = warnings
        if compatible:
            samples = ()
            messages += ("Already compatible.",)
        elif high_risk:
            samples = (("instrumental", 6, "F# minor", "High"), ("instrumental", -6, "F# minor", "High"),
                       ("vocal", 6, "D# major", "High"), ("vocal", -6, "D# major", "High"))
            messages += ("No low-risk option exists.",)
        else:
            samples = (("instrumental", 1, "G major", "Low"), ("vocal", -1, "C# major", "Moderate"),
                       ("instrumental", -4, "D major", "High"), ("vocal", 4, "F# major", "High"))
        options = tuple(SampleOption(rank, stem, shift, key, camelot_position(key), risk)
                        for rank, (stem, shift, key, risk) in enumerate(samples, 1))
        hook.publish(SampleAdvice(meter, options, compatible, high_risk, messages))

    ttk.Button(toolbar, text="Rerun sample", command=replay).pack(side="left")
    picker.bind("<<ComboboxSelected>>", replay)
    AnimatedCamelotWheel(root, hook).pack(fill="both", expand=True)
    replay()
    root.mainloop()


if __name__ == "__main__":
    _demo()
