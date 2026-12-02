"""Read-only Tkinter view of Camelot positions supplied by a meter and advisor."""

from __future__ import annotations

import math
import re
import tkinter as tk
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from tkinter import ttk
from typing import Literal


@dataclass(frozen=True)
class ShiftOption:
    rank: int
    stem: Literal["vocal", "instrumental"]
    semitones: int
    target_position: str
    risk: str
    target_key: str | None = None


@dataclass(frozen=True)
class AdvisorSnapshot:
    vocal_position: str | None
    instrumental_position: str | None
    options: tuple[ShiftOption, ...] = ()
    messages: tuple[str, ...] = ()


def cheapest_options(options: Iterable[ShiftOption]) -> set[ShiftOption]:
    """Highlight all smallest-magnitude published moves in each direction."""
    options = tuple(options)
    cheapest = set()
    for sign in (1, -1):
        group = [option for option in options if sign * option.semitones > 0]
        if group:
            size = min(abs(option.semitones) for option in group)
            cheapest.update(option for option in group if abs(option.semitones) == size)
    return cheapest


class CamelotWheel(ttk.Frame):
    """Embed beside the meter and call show() when its advisor publishes a result."""

    _SIZE = 420
    _VOCAL = "#86D7F4"
    _INSTRUMENTAL = "#CCBEFC"
    _HIGHLIGHT = "#FFE391"
    _NEUTRAL = "#B9C2D0"
    _BACKGROUND = "#151B27"

    def __init__(self, parent, positions: Iterable[str], risk_colors: Mapping[str, str]):
        super().__init__(parent, padding=10)
        self._positions = tuple(dict.fromkeys(positions))
        if not self._positions or any(not re.fullmatch(r"(?:[1-9]|1[0-2])[AB]", code) for code in self._positions):
            raise ValueError("Supply canonical Camelot positions from the meter.")
        self._risk_colors = dict(risk_colors)
        for color in self._risk_colors.values():
            self.winfo_rgb(color)
        self._snapshot: AdvisorSnapshot | None = None

        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        ttk.Label(self, text="Camelot wheel", font=("Segoe UI", 13, "bold")).grid(row=0, column=0, sticky="w")
        self.status_label = ttk.Label(self, wraplength=self._SIZE, justify="left")
        self.status_label.grid(row=1, column=0, sticky="ew", pady=(3, 6))
        self.canvas = tk.Canvas(self, width=self._SIZE, height=self._SIZE,
                                background=self._BACKGROUND, highlightthickness=0)
        self.canvas.grid(row=2, column=0, sticky="nsew")
        self.canvas.bind("<Configure>", self._draw)
        self.legend = ttk.Frame(self)
        self.legend.grid(row=3, column=0, sticky="ew", pady=(7, 4))
        self.options_frame = ttk.Frame(self)
        self.options_frame.grid(row=4, column=0, sticky="ew")
        self.show(None)

    def show(self, snapshot: AdvisorSnapshot | None) -> None:
        """Replace the full view on Tk's UI thread, including an empty result."""
        if snapshot is not None:
            positions = [snapshot.vocal_position, snapshot.instrumental_position,
                         *(option.target_position for option in snapshot.options)]
            unavailable = sorted({code for code in positions if code is not None and code not in self._positions})
            if unavailable:
                self._snapshot = None
                self.status_label.configure(text=f"The meter map does not contain {', '.join(unavailable)}.")
                self._show_options()
                self._draw()
                return
        self._snapshot = snapshot
        if snapshot is None:
            status = "Waiting for advisor results."
        else:
            current = (f"Vocal {snapshot.vocal_position or 'unknown'}   ·   "
                       f"Swapped instrumental {snapshot.instrumental_position or 'unknown'}")
            status = "\n".join((current, *snapshot.messages))
        self.status_label.configure(text=status)
        self._show_options()
        self._draw()

    def _risk_color(self, risk):
        return self._risk_colors.get(risk, self._NEUTRAL)

    def _foreground(self, color):
        red, green, blue = self.winfo_rgb(color)
        return "#121722" if 0.299 * red + 0.587 * green + 0.114 * blue > 35000 else "#FFFFFF"

    def _show_options(self):
        for frame in (self.options_frame, self.legend):
            for widget in frame.winfo_children():
                widget.destroy()
        ttk.Label(self.legend, text="V  Vocal    I  Swapped instrumental    Gold outline  Smallest shift").grid(
            row=0, column=0, columnspan=3, sticky="w",
        )
        options = self._snapshot.options if self._snapshot else ()
        colors = {**self._risk_colors}
        for option in options:
            colors.setdefault(option.risk, self._NEUTRAL)
        if colors:
            ttk.Label(self.legend, text="Artifact risk").grid(row=1, column=0, columnspan=3, sticky="w")
        for index, (risk, color) in enumerate(colors.items()):
            tk.Label(self.legend, text=risk, bg=color, fg=self._foreground(color), padx=6).grid(
                row=2 + index // 3, column=index % 3, sticky="w", padx=(0, 5), pady=2,
            )
        cheapest = cheapest_options(options)
        for row, option in enumerate(options):
            stem = "Vocal" if option.stem == "vocal" else "Instrumental"
            mark = "   ·   Smallest shift" if option in cheapest else ""
            target = f"{option.target_key} ({option.target_position})" if option.target_key else option.target_position
            text = f"#{option.rank}  {stem} {option.semitones:+d} st → {target}   ·   {option.risk}{mark}"
            ttk.Label(self.options_frame, text=text, wraplength=self._SIZE).grid(row=row, column=0, sticky="w")

    def _draw(self, _event=None):
        self.canvas.delete("all")
        width = self.canvas.winfo_width()
        height = self.canvas.winfo_height()
        width = width if width > 1 else self._SIZE
        height = height if height > 1 else self._SIZE
        cx, cy = width / 2, height / 2
        radius = max(1, min(cx, cy) - 10)
        scale = min(1, radius / 200)

        def point(angle, distance):
            return cx + distance * math.cos(angle), cy + distance * math.sin(angle)

        options = self._snapshot.options if self._snapshot else ()
        cheapest = cheapest_options(options)
        marks = defaultdict(list)
        if self._snapshot:
            marks[self._snapshot.vocal_position].append(("V", self._VOCAL, "current-vocal", False))
            marks[self._snapshot.instrumental_position].append(("I", self._INSTRUMENTAL, "current-instrumental", False))
        for option in options:
            arrow = "↑" if option.semitones > 0 else "↓" if option.semitones < 0 else "·"
            stem = "V" if option.stem == "vocal" else "I"
            marks[option.target_position].append((f"{option.rank}{stem}{arrow}", self._risk_color(option.risk),
                                                  f"option-{option.rank}", option in cheapest))

        cells = {}
        for code in self._positions:
            angle = int(code[:-1]) * math.tau / 12 - math.pi / 2
            inner_ring = code.endswith("A")
            low, high = (0.40, 0.69) if inner_ring else (0.70, 1.0)
            cells[code] = (angle, low)
            angles = [angle + step * math.pi / 60 for step in range(-5, 6)]
            sector = [point(a, radius * high) for a in angles] + [point(a, radius * low) for a in reversed(angles)]
            self.canvas.create_polygon(*[value for pair in sector for value in pair],
                                       fill="#283549" if inner_ring else "#273149",
                                       outline="#52617A", tags=(f"sector-{code}",))
            self.canvas.create_text(*point(angle, radius * (low + 0.059)), text=code,
                                    fill="#ECF0F9", font=("Segoe UI", max(6, round(10 * scale)), "bold"))

        for code, (angle, low) in cells.items():
            badges = marks[code]
            for i, (label, color, tag, highlight) in enumerate(badges):
                row, column = divmod(i, 3)
                row_size = min(3, len(badges) - row * 3)
                offset = (column - (row_size - 1) / 2) * 0.19
                distance = radius * (low + 0.155 + row * 0.093)
                x, y = point(angle + offset, distance)
                edge = self._HIGHLIGHT if highlight else self._BACKGROUND
                w, h = 10 * scale, 7.5 * scale
                self.canvas.create_oval(x - w, y - h, x + w, y + h, fill=color, outline=edge,
                                        width=3 if highlight else 1, tags=(tag, "marker"))
                tags = (tag, "cheapest") if highlight else (tag,)
                self.canvas.create_text(x, y, text=label, fill=self._foreground(color),
                                        font=("Segoe UI", max(5, round(7 * scale)), "bold"), tags=tags)
