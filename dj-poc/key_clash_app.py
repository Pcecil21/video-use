"""Inspect an Audio Blend report in the Key Clash Meter and Camelot wheel."""

from __future__ import annotations

import argparse
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from camelot_wheel import AdvisorSnapshot, CamelotWheel, ShiftOption
from key_clash_meter import CAMELOT_POSITIONS, KeyReading, read_report
from key_shift_advisor import Advice, KeyShiftAdvisor

RISK_COLORS = {"Low": "#86DBB4", "Moderate": "#F4CB7C", "High": "#F4A3A8"}


def wheel_snapshot(advice: Advice) -> AdvisorSnapshot:
    options = tuple(ShiftOption(option.rank, option.stem, option.semitones, option.target_position, option.risk, option.target_key)
                    for option in advice.options)
    return AdvisorSnapshot(advice.meter.vocal.position, advice.meter.instrumental.position, options, advice.messages)


def key_text(reading: KeyReading) -> str:
    key = reading.key or "Unknown"
    if reading.position:
        key += f"  ·  {reading.position}"
    if reading.confidence is not None:
        key += f"  ·  confidence {reading.confidence:.2f}"
    return key


def meter_lines(advice: Advice) -> tuple[str, ...]:
    meter = advice.meter
    lines = [f"Vocal  {key_text(meter.vocal)}",
             f"Instrumental detected  {key_text(meter.instrumental_detected)}",
             f"Instrumental at handoff  {key_text(meter.instrumental)}"]
    if meter.pitch_shift_semitones is not None:
        lines.append(f"Blend pitch offset  {meter.pitch_shift_semitones:+g} st")
    if meter.distance is not None:
        lines.append(f"Camelot distance  {meter.distance}")
    return tuple(lines)


def print_advice(advice: Advice) -> None:
    for source in advice.meter.sources:
        print(source)
    print(*meter_lines(advice), *advice.messages, sep="\n")
    for option in advice.options:
        print(f"#{option.rank}  {option.stem} {option.semitones:+d} st → "
              f"{option.target_key} ({option.target_position})  ·  {option.risk} risk")


class KeyClashWindow(ttk.Frame):
    def __init__(self, root: tk.Tk, report: Path | None = None):
        super().__init__(root, padding=12)
        self._report = report
        self._advisor = KeyShiftAdvisor()
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        toolbar = ttk.Frame(self)
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        toolbar.columnconfigure(2, weight=1)
        ttk.Button(toolbar, text="Open report…", command=self.open_report).grid(row=0, column=0, padx=(0, 6))
        ttk.Button(toolbar, text="Rerun advisor", command=self.rerun).grid(row=0, column=1, padx=(0, 10))
        self.report_label = ttk.Label(toolbar, wraplength=570)
        self.report_label.grid(row=0, column=2, sticky="w")

        pane = ttk.Frame(self)
        pane.grid(row=1, column=0, sticky="nsew")
        pane.columnconfigure(1, weight=1)
        pane.rowconfigure(0, weight=1)
        meter = ttk.Frame(pane, padding=(12, 10, 12, 10))
        meter.grid(row=0, column=0, sticky="nsew")
        ttk.Label(meter, text="Overlap keys", font=("Segoe UI", 13, "bold")).grid(row=0, column=0, sticky="w")
        self.sources_label = ttk.Label(meter, width=37, wraplength=280, justify="left")
        self.sources_label.grid(row=1, column=0, sticky="nw", pady=(8, 12))
        ttk.Separator(meter).grid(row=2, column=0, sticky="ew", pady=(0, 12))
        self.readings_label = ttk.Label(meter, width=37, wraplength=280, justify="left")
        self.readings_label.grid(row=3, column=0, sticky="nw")
        self.message_label = ttk.Label(meter, width=37, wraplength=280, justify="left")
        self.message_label.grid(row=4, column=0, sticky="nw", pady=(12, 0))

        self.wheel = CamelotWheel(pane, CAMELOT_POSITIONS, RISK_COLORS)
        self.wheel.grid(row=0, column=1, sticky="nsew")
        self._unsubscribe = self._advisor.subscribe(self._present)
        self.rerun()

    def open_report(self) -> None:
        path = filedialog.askopenfilename(parent=self, title="Open an Audio Blend report",
                                          filetypes=(("JSON reports", "*.json"),))
        if path:
            self._report = Path(path)
            self.rerun()

    def rerun(self) -> None:
        if self._report is None:
            self.report_label.configure(text="Select an Audio Blend stem report.")
            return
        self.report_label.configure(text=str(self._report))
        try:
            meter = read_report(self._report)
        except (OSError, ValueError) as error:
            self.sources_label.configure(text="")
            self.readings_label.configure(text="")
            self.message_label.configure(text=str(error))
            self.wheel.show(None)
            return
        self._advisor.rerun(meter)

    def _present(self, advice: Advice) -> None:
        self.sources_label.configure(text="\n\n".join(Path(path).stem for path in advice.meter.sources))
        self.readings_label.configure(text="\n\n".join(meter_lines(advice)))
        self.message_label.configure(text="\n".join(advice.messages))
        self.wheel.show(wheel_snapshot(advice))

    def destroy(self) -> None:
        self._unsubscribe()
        super().destroy()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="An existing stem-blend report.json")
    parser.add_argument("--console", action="store_true", help="Print the meter and ranked options in the terminal")
    args = parser.parse_args()
    if args.console:
        if args.report is None:
            parser.error("--console requires --report.")
        try:
            result = KeyShiftAdvisor().rerun(read_report(args.report))
        except (OSError, ValueError) as error:
            parser.exit(2, f"{error}\n")
        print_advice(result)
    else:
        root = tk.Tk()
        root.title("Key Clash Meter")
        root.minsize(750, 570)
        KeyClashWindow(root, args.report).pack(fill="both", expand=True)
        root.mainloop()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
