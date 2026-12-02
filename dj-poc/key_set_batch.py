"""Start existing Audio Blend jobs for consecutive tracks in a set."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path


_BLEND_SCRIPT = Path(__file__).with_name("stem_blend.py").resolve()
_BUNDLED_RUBBERBAND = Path(
    "dj-poc/tools/rubberband-4.0.0/rubberband-4.0.0-gpl-executable-windows/rubberband-r3.exe"
)
_CUE_NAMES = frozenset(("bpm1", "bpm2", "phrase1", "phrase2", "meter", "window1", "window2"))


@dataclass(frozen=True, slots=True)
class Transition:
    index: int
    outgoing: Path
    incoming: Path
    report: Path

    @property
    def log(self) -> Path:
        return self.report.parent.with_suffix(".log")


def make_transitions(songs: Sequence[Path], output: Path) -> tuple[Transition, ...]:
    """Plan the adjacent pairs in the supplied order without touching the filesystem."""
    if len(songs) < 2:
        raise ValueError("Select at least two songs.")
    tracks = tuple(path.expanduser().resolve() for path in songs)
    for path in tracks:
        if not path.is_file():
            raise ValueError(f"Song file was not found at {path}.")
    output = output.expanduser().resolve()
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError(f"Choose a new or empty output folder. {output} is already in use.")

    transitions = []
    for index, (outgoing, incoming) in enumerate(zip(tracks, tracks[1:]), 1):
        if outgoing == incoming:
            raise ValueError(f"Transition {index} needs two different songs.")
        report = output / f"transition-{index:03d}" / "report.json"
        transitions.append(Transition(index, outgoing, incoming, report))
    return tuple(transitions)


def _finite(value: object, label: str) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            if math.isfinite(value):
                return float(value)
        except OverflowError:
            pass
    raise ValueError(f"{label} must be a finite number.")


def _cue_arguments(index: int, cues: dict[str, object]) -> tuple[str, ...]:
    arguments = []
    for key, value in cues.items():
        label = f"Transition {index} {key}"
        if key not in _CUE_NAMES:
            raise ValueError(f"{label} is not an Audio Blend timing cue.")
        if key.startswith("window"):
            if not isinstance(value, list) or len(value) != 2:
                raise ValueError(f"{label} requires two seconds values.")
            start, end = (_finite(second, label) for second in value)
            if start < 0 or end - start < 1:
                raise ValueError(f"{label} must start at zero or later and be at least one second long.")
            arguments.extend((f"--{key}", str(start), str(end)))
        elif key == "meter":
            if type(value) is not int or not 2 <= value <= 12:
                raise ValueError(f"{label} must be an integer from 2 to 12.")
            arguments.extend(("--meter", str(value)))
        else:
            number = _finite(value, label)
            if key.startswith("bpm") and number <= 0:
                raise ValueError(f"{label} must be positive.")
            if number < 0:
                raise ValueError(f"{label} must be zero or later.")
            arguments.extend((f"--{key}", str(number)))
    return tuple(arguments)


def load_cues(path: Path | None, count: int) -> dict[int, tuple[str, ...]]:
    """Read optional confirmed timing cues keyed by 1-based transition number."""
    if path is None:
        return {}
    data = json.loads(path.expanduser().read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("The cue file must be a JSON object keyed by transition number.")
    indices = {str(index): index for index in range(1, count + 1)}
    result = {}
    for key, cues in data.items():
        index = indices.get(key)
        if index is None or not isinstance(cues, dict):
            raise ValueError(f"Cue entry {key!r} must name a transition from 1 to {count} and contain an object.")
        result[index] = _cue_arguments(index, cues)
    return result


def start_transition(transition: Transition, cue_args: Sequence[str] = ()) -> subprocess.Popen:
    """Launch one Audio Blend child, letting the caller poll it without blocking Tk."""
    if transition.report.parent.exists():
        raise ValueError(f"Transition output already exists at {transition.report.parent}.")

    env = os.environ.copy()
    if not env.get("DJ_POC_RUBBERBAND"):
        local_data = env.get("LOCALAPPDATA")
        bundled = Path(local_data) / _BUNDLED_RUBBERBAND if local_data else None
        rubberband = str(bundled) if bundled and bundled.is_file() else (
            shutil.which("rubberband-r3") or shutil.which("rubberband")
        )
        if rubberband:
            env["DJ_POC_RUBBERBAND"] = rubberband

    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe" and python.with_name("python.exe").is_file():
        python = python.with_name("python.exe")
    argv = [
        str(python), "-B", "-u", str(_BLEND_SCRIPT),
        str(transition.outgoing), str(transition.incoming), "--out", str(transition.report.parent),
        *cue_args,
    ]
    with transition.log.open("xb") as log:
        return subprocess.Popen(
            argv, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )


def failure_reason(transition: Transition, code: int) -> str:
    """Prefer the reason recorded by Audio Blend over a raw child exit code."""
    try:
        report = json.loads(transition.report.read_text(encoding="utf-8-sig"))
        reason = report.get("reason") if isinstance(report, dict) else None
        if isinstance(reason, str) and reason.strip():
            return reason.strip()
    except (OSError, ValueError):
        pass

    try:
        with transition.log.open("rb") as log:
            length = log.seek(0, os.SEEK_END)
            log.seek(max(0, length - 8192))
            lines = log.read().decode("utf-8", errors="replace").splitlines()
        for line in reversed(lines):
            if line.strip():
                return line.strip()
    except OSError:
        pass
    return f"Audio Blend exited with code {code} without a usable report."
