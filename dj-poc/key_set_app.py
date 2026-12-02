"""Review the adjacent transitions of an ordered set in one Camelot window."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
import tkinter as tk
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, ttk

from animated_camelot_overlay import AnimatedCamelotWheel
from key_clash_app import meter_lines
from key_clash_meter import MeterResult, read_report
from key_set_batch import failure_reason, load_cues, make_transitions, start_transition
from key_shift_advisor import KeyShiftAdvisor


@dataclass
class TransitionRow:
    title: str
    report: Path
    state: str = "Queued"
    meter: MeterResult | None = None
    error: str = ""

    def load(self) -> None:
        try:
            self.meter = read_report(self.report)
        except (OSError, ValueError) as error:
            self.state = "Needs review"
            self.error = str(error)
            return
        if len(self.meter.sources) == 2:
            self.title = " → ".join(Path(source).stem for source in self.meter.sources)
        self.state = {True: "Compatible", False: "Key clash", None: "Keys unresolved"}[self.meter.compatible]


class KeySetWindow(ttk.Frame):
    def __init__(self, root):
        super().__init__(root, padding=12)
        self._advisor = KeyShiftAdvisor()
        self._songs = []
        self._report_order = ()
        self._rows = []
        self._queue = deque()
        self._active = None
        self._mix_process = None
        self._poll_id = None
        self._shown = None
        self._cue_args = {}
        self.columnconfigure(0, weight=1)
        self.columnconfigure(1, weight=1)
        self.rowconfigure(1, weight=1)

        toolbar = ttk.Frame(self)
        toolbar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        self._controls = []
        for column, (title, action) in enumerate((("Add songs…", self.choose_songs),
                                                  ("Analyze set…", self.choose_output),
                                                  ("Add reports…", self.choose_reports),
                                                  ("Render continuous mix…", self.choose_mix))):
            button = ttk.Button(toolbar, text=title, command=action)
            button.grid(row=0, column=column, sticky="w", padx=(0, 6))
            self._controls.append(button)

        left = ttk.Frame(self)
        left.grid(row=1, column=0, sticky="nsew", padx=(0, 12))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(4, weight=1)
        ttk.Label(left, text="Song order", font=("Segoe UI", 11, "bold")).grid(row=0, column=0, sticky="w")
        self.song_list = tk.Listbox(left, height=5, width=38, exportselection=False)
        self.song_list.grid(row=1, column=0, sticky="ew")
        order = ttk.Frame(left)
        order.grid(row=2, column=0, sticky="w", pady=(4, 10))
        for column, (title, action) in enumerate((("Move up", lambda: self.move_song(-1)),
                                                  ("Move down", lambda: self.move_song(1)),
                                                  ("Remove", self.remove_song))):
            button = ttk.Button(order, text=title, command=action)
            button.grid(row=0, column=column, padx=(0, 6))
            self._controls.append(button)
        ttk.Label(left, text="Transitions", font=("Segoe UI", 11, "bold")).grid(row=3, column=0, sticky="w")
        table = ttk.Frame(left)
        table.grid(row=4, column=0, sticky="nsew")
        table.rowconfigure(0, weight=1)
        table.columnconfigure(0, weight=1)
        self.transition_list = ttk.Treeview(table, columns=("pair", "state"), show="headings", height=6,
                                            selectmode="browse")
        self.transition_list.heading("pair", text="Adjacent pair")
        self.transition_list.heading("state", text="Status")
        self.transition_list.column("pair", width=315, minwidth=160)
        self.transition_list.column("state", width=105, stretch=False)
        self.transition_list.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.transition_list.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.transition_list.configure(yscrollcommand=scroll.set)
        self.transition_list.bind("<<TreeviewSelect>>", self.select_transition)

        self.details = ttk.Label(left, text="Add songs or open saved transition reports.", wraplength=400, justify="left")
        self.details.grid(row=5, column=0, sticky="ew", pady=(6, 0))
        self.status = ttk.Label(self, wraplength=880, justify="left")
        self.status.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self.wheel = AnimatedCamelotWheel(self, self._advisor)
        self.wheel.grid(row=1, column=1, sticky="nsew")
        self._set_busy(False)

    def _set_busy(self, busy):
        for button in self._controls:
            button.state(["disabled" if busy else "!disabled"])
        if len(self._songs) < 2:
            self._controls[1].state(["disabled"])
            self._controls[3].state(["disabled"])

    def choose_mix(self):
        directory = filedialog.askdirectory(parent=self, title="Save the continuous WAV and mix plan")
        if directory:
            try:
                job = Path(tempfile.mkdtemp(prefix="continuous-set-", dir=directory))
                self.start_mix(job)
            except (OSError, ValueError) as error:
                self.status.configure(text=str(error))

    def start_mix(self, job):
        if self._active or self._mix_process or self._queue:
            raise ValueError("A set job is already running.")
        songs = tuple(path.resolve(strict=True) for path in self._songs)
        if len(songs) < 2 or not all(path.is_file() for path in songs):
            raise ValueError("Select at least two local audio files.")
        self._mix_stage(job, songs, "plan")

    def _mix_stage(self, job, songs, stage):
        engine = Path(__file__).resolve().parents[1] / ".agents/skills/dj-mix/scripts/dj_mix.py"
        default = Path(os.environ.get("LOCALAPPDATA", "")) / "dj-mix/venv/Scripts/python.exe"
        python = Path(os.environ.get("DJ_MIX_PYTHON") or default)
        if not python.is_file():
            raise ValueError("Install the DJ Mix environment using .agents/skills/dj-mix/setup.ps1.")
        plan = job / "mix-plan.json"
        args = (["plan", "--mode", "club", "--keep-order", "--require-all", "--preserve-key",
                 "--transition-bars", "8", "--crossfade-cuts", "--job", job, "--", *songs] if stage == "plan" else
                ["render", "--plan", plan, "--out", job / "audio"])
        with (job / f"{stage}.log").open("xb") as log:
            self._mix_process = subprocess.Popen([python, engine, *args], stdin=subprocess.DEVNULL,
                                                 stdout=log, stderr=subprocess.STDOUT,
                                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self._set_busy(True)
        self.status.configure(text="Planning the continuous mix…" if stage == "plan" else "Rendering the continuous WAV…")
        self._poll_id = self.after(250, self._poll_mix, job, songs, stage)

    def _poll_mix(self, job, songs, stage):
        self._poll_id = None
        code = self._mix_process.poll()
        if code is None:
            self._poll_id = self.after(250, self._poll_mix, job, songs, stage)
            return
        self._mix_process = None
        self._set_busy(False)
        try:
            if code:
                log = job / f"{stage}.log"
                with log.open("rb") as handle:
                    handle.seek(max(0, handle.seek(0, os.SEEK_END) - 4096))
                    detail = handle.read().decode("utf-8", "replace").strip().splitlines()
                raise ValueError(f"{detail[-1] if detail else 'Mix job failed'}. See {log}")
            if stage == "plan":
                plan = json.loads((job / "mix-plan.json").read_bytes())
                order = tuple(Path(plan["tracks"][clip["track"]]["path"]).resolve() for clip in plan["clips"])
                if order != songs:
                    raise ValueError("The plan did not include every song in the selected order.")
                self._mix_stage(job, songs, "render")
            else:
                self.status.configure(text=f"Continuous mix saved to {job / 'audio' / 'mix.wav'}")
        except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
            self.status.configure(text=str(error))

    def load_songs(self, songs):
        self._report_order = ()
        self._songs.extend(Path(song) for song in songs)
        self._draw_songs()

    def choose_songs(self):
        paths = filedialog.askopenfilenames(parent=self, title="Add songs in set order",
                                            filetypes=(("Audio files", "*.mp3 *.wav *.m4a *.flac *.aiff *.aif *.ogg *.opus *.aac"),
                                                       ("All files", "*.*")))
        self.load_songs(paths)

    def _draw_songs(self):
        self.song_list.delete(0, "end")
        for index, song in enumerate(self._songs, 1):
            self.song_list.insert("end", f"{index}. {song.stem}")
        self._set_busy(self._active is not None or self._mix_process is not None)

    def move_song(self, offset):
        selected = self.song_list.curselection()
        if selected:
            first = selected[0]
            second = first + offset
            if 0 <= second < len(self._songs):
                self._songs[first], self._songs[second] = self._songs[second], self._songs[first]
                self._draw_songs()
                self.song_list.selection_set(second)

    def remove_song(self):
        selected = self.song_list.curselection()
        if selected:
            del self._songs[selected[0]]
            self._draw_songs()

    def choose_reports(self):
        paths = filedialog.askopenfilenames(parent=self, title="Add Audio Blend reports",
                                            filetypes=(("JSON reports", "*.json"),))
        self.add_reports(paths)

    def add_reports(self, paths):
        initial_count = len(self._rows)
        follow_reports = not self._songs or tuple(self._songs) == self._report_order
        for path in map(Path, paths):
            row = TransitionRow(path.parent.name, path)
            row.load()
            self._append_row(row)
        if len(self._rows) > initial_count:
            if follow_reports:
                self._songs = self._report_songs()
                self._report_order = tuple(self._songs)
                self._draw_songs()
            self.transition_list.selection_set(str(initial_count + 1))
            self.select_transition()
            self.status.configure(text=f"{len(self._rows)} transitions loaded.")

    def _report_songs(self):
        songs = []
        for row in self._rows:
            if row.meter is None or len(row.meter.sources) != 2:
                return []
            first, second = map(Path, row.meter.sources)
            if songs and songs[-1] != first:
                return []
            if not songs:
                songs.append(first)
            songs.append(second)
        return songs

    def _row_values(self, index, row):
        return f"{index}. {row.title}", row.state

    def _append_row(self, row):
        self._rows.append(row)
        index = len(self._rows)
        self.transition_list.insert("", "end", iid=str(index), values=self._row_values(index, row))

    def select_transition(self, _event=None):
        selected = self.transition_list.selection()
        if not selected:
            return
        index = int(selected[0])
        row = self._rows[index - 1]
        shown = index, row.state, row.meter
        if shown == self._shown:
            return
        self._shown = shown
        if row.meter is None:
            self.wheel.grid_remove()
            self.details.configure(text=f"{row.title}\n{row.error or row.state}")
        else:
            advice = self._advisor.rerun(row.meter)
            self.wheel.grid()
            self.details.configure(text="\n".join((row.title, *meter_lines(advice))))

    def choose_output(self):
        directory = filedialog.askdirectory(parent=self, title="Choose where to save this set's reports")
        if directory:
            try:
                output = Path(tempfile.mkdtemp(prefix="camelot-set-", dir=directory))
                self.start_batch(self._songs, output)
            except (OSError, ValueError) as error:
                self.status.configure(text=str(error))

    def start_batch(self, songs, output, cues=None):
        if self._active is not None or self._queue or self._mix_process is not None:
            raise ValueError("Set analysis is already running.")
        transitions = make_transitions(songs, output)
        cue_args = load_cues(cues, len(transitions))
        output.mkdir(parents=True, exist_ok=True)
        self._cue_args = cue_args
        self._report_order = ()
        self._queue = deque(transitions)
        children = self.transition_list.get_children()
        if children:
            self.transition_list.delete(*children)
        self._rows.clear()
        self._shown = None
        for transition in transitions:
            self._append_row(TransitionRow(f"{transition.outgoing.stem} → {transition.incoming.stem}", transition.report))
        self.transition_list.selection_set("1")
        self.select_transition()
        self._set_busy(True)
        self._start_next()

    def _refresh_row(self, index):
        self.transition_list.item(str(index), values=self._row_values(index, self._rows[index - 1]))
        self.select_transition()

    def _start_next(self):
        while self._queue:
            transition = self._queue.popleft()
            row = self._rows[transition.index - 1]
            try:
                process = start_transition(transition, self._cue_args.get(transition.index, ()))
            except (OSError, ValueError) as error:
                row.state, row.error = "Needs review", str(error)
                self._refresh_row(transition.index)
                continue
            self._active = transition, process
            row.state = "Analyzing"
            self._refresh_row(transition.index)
            self.status.configure(text=f"Analyzing transition {transition.index} of {len(self._rows)}…")
            self._poll_id = self.after(180, self._poll)
            return
        ready = sum(row.meter is not None for row in self._rows)
        self._set_busy(False)
        self.status.configure(text=f"{ready} of {len(self._rows)} transitions analyzed. Select a row to review it.")

    def _poll(self):
        self._poll_id = None
        transition, process = self._active
        code = process.poll()
        if code is None:
            self._poll_id = self.after(180, self._poll)
            return
        row = self._rows[transition.index - 1]
        if code == 0:
            row.load()
        else:
            row.state, row.error = "Needs review", failure_reason(transition, code)
        self._active = None
        self._refresh_row(transition.index)
        self._start_next()

    def destroy(self):
        if self._mix_process is not None and self._mix_process.poll() is None:
            self._mix_process.terminate()
        if self._poll_id is not None:
            self.after_cancel(self._poll_id)
        if self._active is not None:
            _, process = self._active
            if process.poll() is None:
                process.terminate()
        super().destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--reports", nargs="+", type=Path, help="Existing transition reports in set order")
    inputs.add_argument("--tracks", nargs="+", type=Path, help="Audio files in set order")
    parser.add_argument("--out", type=Path, help="Fresh output folder for --tracks")
    parser.add_argument("--cues", type=Path, help="Optional per-transition timing overrides as JSON")
    args = parser.parse_args()
    if args.cues and args.out is None:
        parser.error("--cues requires --out for pair analysis.")
    if not args.tracks and (args.out or args.cues):
        parser.error("--out and --cues require --tracks.")

    root = tk.Tk()
    root.title("Camelot Set Review")
    root.minsize(850, 595)
    window = KeySetWindow(root)
    window.pack(fill="both", expand=True)
    if args.reports:
        window.add_reports(args.reports)
    if args.tracks:
        window.load_songs(args.tracks)
    if args.tracks and args.out:
        try:
            window.start_batch(args.tracks, args.out, args.cues)
        except (OSError, ValueError) as error:
            root.destroy()
            parser.exit(2, f"{error}\n")
    root.mainloop()


if __name__ == "__main__":
    main()
