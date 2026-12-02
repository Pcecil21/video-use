"""Read stem blend reports and compare the keys heard in the overlap."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import NamedTuple


_NOTES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
# Camelot key chart and basic moves from https://mixedinkey.com/camelot-wheel/.
_ROWS = (
    ("A", "minor", ("G#", "D#", "A#", "F", "C", "G", "D", "A", "E", "B", "F#", "C#")),
    ("B", "major", ("B", "F#", "C#", "G#", "D#", "A#", "F", "C", "G", "D", "A", "E")),
)
_CAMELOT = {
    (_NOTES.index(note), mode): f"{number}{ring}"
    for ring, mode, notes in _ROWS
    for number, note in enumerate(notes, start=1)
}
CAMELOT_POSITIONS = tuple(_CAMELOT.values())
_MIN_CONFIDENCE = 0.32


class KeyReading(NamedTuple):
    key: str | None
    position: str | None
    confidence: float | None


class MeterResult(NamedTuple):
    sources: tuple[str, ...]
    vocal: KeyReading
    instrumental_detected: KeyReading
    instrumental: KeyReading
    pitch_shift_semitones: float | None
    distance: int | None
    compatible: bool | None
    low_confidence: tuple[str, ...]
    messages: tuple[str, ...]


def _parse_key(key: str) -> tuple[int, str] | None:
    match = re.fullmatch(r"([A-G])([#b♯♭]?)\s+(major|minor)", key.strip(), re.IGNORECASE)
    if not match:
        return None
    note, accidental, mode = match.groups()
    offset = {"": 0, "#": 1, "♯": 1, "b": -1, "♭": -1}[accidental.lower()]
    return (_NOTES.index(note.upper()) + offset) % 12, mode.lower()


def camelot_position(key: str | None) -> str | None:
    """Look up a major or minor key, including enharmonic spellings."""
    return _CAMELOT.get(_parse_key(key)) if key is not None else None


def transpose_key(key: str, semitones: int) -> str:
    """Return the key at an integer semitone offset without changing its mode."""
    parsed = _parse_key(key)
    if parsed is None:
        raise ValueError(f"Unsupported musical key {key!r}.")
    tonic, mode = parsed
    return f"{_NOTES[(tonic + semitones) % 12]} {mode}"


def camelot_distance(a: str, b: str) -> int:
    """Count the shortest number of wheel steps, including a relative-key step."""
    if a not in CAMELOT_POSITIONS or b not in CAMELOT_POSITIONS:
        raise ValueError("Use valid Camelot positions for both keys.")
    around = abs(int(a[:-1]) - int(b[:-1]))
    return min(around, 12 - around) + int(a[-1] != b[-1])


def is_compatible(a: str, b: str) -> bool:
    """Check same-key, adjacent-number and relative-key matches."""
    return camelot_distance(a, b) <= 1


def _number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite number.")
    try:
        number = float(value)
    except OverflowError as error:
        raise ValueError(f"{label} must be a finite number.") from error
    if not math.isfinite(number):
        raise ValueError(f"{label} must be a finite number.")
    return number


def _reading(estimate: object, role: str) -> KeyReading:
    if not isinstance(estimate, dict):
        raise ValueError(f"The report is missing the {role} overlap key estimate.")
    key = estimate.get("key")
    if key is not None and not isinstance(key, str):
        raise ValueError(f"The {role} key must be a key name or null.")
    position = camelot_position(key)
    if key is not None and position is None:
        raise ValueError(f"Unsupported {role} key {key!r} in the report.")
    confidence = estimate.get("key_confidence")
    if confidence is not None:
        confidence = _number(confidence, f"{role.capitalize()} key confidence")
        if not 0 <= confidence <= 1:
            raise ValueError(f"{role.capitalize()} key confidence must be between 0 and 1.")
    return KeyReading(key, position, confidence)


def _instrumental_offset(report: dict) -> tuple[float | None, str | None]:
    offsets = []
    for field in ("render", "plan"):
        section = report.get(field)
        if section is None:
            continue
        if not isinstance(section, dict):
            raise ValueError(f"The report's {field} must be an object.")
        offset = section.get("pitch_shift_semitones")
        if offset is not None:
            offsets.append(_number(offset, f"{field.capitalize()} instrumental pitch shift"))
    if not offsets:
        return None, "Instrumental pitch shift is unspecified. The post-stretch key is unknown."
    if len(offsets) == 2 and offsets[0] != offsets[1]:
        return None, "The plan and render disagree about the instrumental pitch shift."
    return offsets[0], None


def read_report(path: Path) -> MeterResult:
    """Inspect a saved Audio Blend stem report without analyzing or editing audio."""
    report = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(report, dict) or not isinstance(report.get("overlap_keys"), dict):
        raise ValueError("Use an Audio Blend stem report with overlap key estimates.")
    sources = report.get("sources", [])
    if not isinstance(sources, list) or any(not isinstance(source, str) for source in sources):
        raise ValueError("The report's sources must be a list of paths.")

    overlap = report["overlap_keys"]
    vocal = _reading(overlap.get("outgoing_vocal"), "vocal")
    detected = _reading(overlap.get("incoming_instrumental"), "instrumental")
    offset, offset_issue = _instrumental_offset(report)
    messages = []
    low_confidence = []
    for role, reading in (("vocal", vocal), ("instrumental", detected)):
        if reading.key is None:
            messages.append(f"The {role} key was unresolved in the overlap.")
        if reading.confidence is not None and reading.confidence < _MIN_CONFIDENCE:
            low_confidence.append(role)
            messages.append(f"Low {role} key confidence ({reading.confidence:.2f}).")

    instrumental = KeyReading(None, None, detected.confidence)
    if offset is None:
        if offset_issue:
            messages.append(offset_issue)
    elif not offset.is_integer():
        messages.append(f"Fractional instrumental pitch shift ({offset:+g} st) leaves the post-stretch key unknown.")
    elif detected.key is not None:
        key = transpose_key(detected.key, int(offset)) if offset else detected.key
        instrumental = KeyReading(key, camelot_position(key), detected.confidence)

    distance = None
    if vocal.position is not None and instrumental.position is not None:
        distance = camelot_distance(vocal.position, instrumental.position)
    compatible = distance <= 1 if distance is not None else None
    if compatible is False:
        messages.append("Potential key clash.")
    return MeterResult(tuple(sources), vocal, detected, instrumental, offset, distance,
                       compatible, tuple(low_confidence), tuple(messages))
