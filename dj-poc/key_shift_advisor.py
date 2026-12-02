"""Suggest compatible key shifts and publish immutable results to the wheel."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Literal, NamedTuple

from key_clash_meter import MeterResult, camelot_position, is_compatible, transpose_key


Stem = Literal["vocal", "instrumental"]
_RISKS = ("Low", "Moderate", "High")
_LOGGER = logging.getLogger(__name__)


class RankedShift(NamedTuple):
    rank: int
    stem: Stem
    semitones: int
    target_key: str
    target_position: str
    risk: str


class Advice(NamedTuple):
    meter: MeterResult
    options: tuple[RankedShift, ...]
    already_compatible: bool
    no_low_risk_option: bool
    messages: tuple[str, ...]


def _risk(stem: Stem, semitones: int, previous_instrumental_shift: float) -> str:
    # Budget additional and previous pitch processing separately. Reversing an
    # earlier shift on an already rendered stem cannot recover its clean input.
    cost = abs(semitones) + (1 if stem == "vocal" else abs(previous_instrumental_shift))
    if cost <= 1:
        return "Low"
    if cost <= 3:
        return "Moderate"
    return "High"


def advise(meter: MeterResult) -> Advice:
    """Rank the nearest compatible shift for each stem and direction."""
    if meter.compatible is True:
        return Advice(meter, (), True, False, meter.messages + ("Already compatible.",))
    if meter.compatible is None:
        return Advice(meter, (), False, False, meter.messages)

    stems: tuple[Stem, ...] = ("instrumental", "vocal")
    pairs = ((meter.instrumental, meter.vocal), (meter.vocal, meter.instrumental))
    previous_shift = meter.pitch_shift_semitones or 0.0
    candidates = []
    for stem, (moving, fixed) in zip(stems, pairs, strict=True):
        if moving.key is None or fixed.position is None:
            continue
        for sign in (1, -1):
            for magnitude in range(1, 12):
                semitones = sign * magnitude
                target_key = transpose_key(moving.key, semitones)
                target_position = camelot_position(target_key)
                if target_position and is_compatible(target_position, fixed.position):
                    candidates.append((stem, semitones, target_key, target_position,
                                       _risk(stem, semitones, previous_shift)))
                    break

    # Stable order keeps instrumental before vocal, then up before down on ties.
    candidates.sort(key=lambda item: (_RISKS.index(item[4]), abs(item[1])))
    options = tuple(RankedShift(rank, *candidate) for rank, candidate in enumerate(candidates, 1))
    no_low_risk = all(option.risk != "Low" for option in options)
    messages = meter.messages + (("No low-risk option exists.",) if no_low_risk else ())
    return Advice(meter, options, False, no_low_risk, messages)


class KeyShiftAdvisor:
    """Publish each completed rerun synchronously on the calling thread."""

    def __init__(self) -> None:
        self._snapshot: Advice | None = None
        self._subscribers: dict[object, Callable[[Advice], None]] = {}

    def rerun(self, meter: MeterResult) -> Advice:
        result = advise(meter)
        self._snapshot = result
        for callback in tuple(self._subscribers.values()):
            try:
                callback(result)
            except Exception:
                _LOGGER.exception("Key Shift Advisor subscriber failed.")
        return result

    def read_overlay_snapshot(self) -> Advice | None:
        """Return the last immutable published result, or None before the first run."""
        return self._snapshot

    def subscribe(self, callback: Callable[[Advice], None]) -> Callable[[], None]:
        """Call callback on subsequent completed reruns and return an unsubscribe function."""
        token = object()
        self._subscribers[token] = callback

        def unsubscribe() -> None:
            self._subscribers.pop(token, None)

        return unsubscribe
