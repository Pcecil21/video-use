"""Choose a bounded vocal switch using levels on the rendered sample clock."""

from __future__ import annotations

import numpy as np


def _fade_side_db(audio, point, window, *, outgoing):
    """Use the loudest short frame across the expected fade interval."""
    offsets = (-3, -2, -1) if outgoing else (0, 1, 2)
    powers = []
    for offset in offsets:
        start = max(0, point + offset * window)
        end = min(len(audio), point + (offset + 1) * window)
        if end > start:
            frame = audio[start:end]
            powers.append(float(np.mean(np.square(frame, dtype=np.float64))))
    return 10 * np.log10(max(1e-12, max(powers, default=0)))


def choose_handoff(outgoing: np.ndarray, incoming: np.ndarray, *, boundary: int,
                   first: int, last: int, rate: int, at: int | None = None) -> tuple[int, dict]:
    """Return a switch sample and level evidence ordered outgoing, then incoming."""
    if (outgoing.ndim != 2 or outgoing.shape[1] != 2 or incoming.shape != outgoing.shape
            or rate <= 0 or not 0 <= first <= boundary <= last < len(outgoing)):
        raise ValueError("Vocal handoff needs aligned stereo stems and valid sample bounds.")
    if at is not None and not first <= at <= last:
        raise ValueError("Manual vocal handoff is outside the allowed sample range.")

    step = max(1, round(rate * 0.010))
    window = max(1, round(rate * 0.030))
    extra = [boundary, last] if at is None else [boundary, last, at]
    points = np.unique(np.r_[np.arange(first, last + 1, step), extra])
    out_db = np.array([_fade_side_db(outgoing, int(point), window, outgoing=True) for point in points])
    in_db = np.array([_fade_side_db(incoming, int(point), window, outgoing=False) for point in points])
    # The incoming lane starts at zero gain, so it can tolerate a slightly less quiet entrance.
    out_limit = float(np.clip(np.percentile(out_db, 90) - 8, -38, -27))
    in_limit = float(np.clip(np.percentile(in_db, 90) - 6, -38, -24))
    at_boundary = int(np.searchsorted(points, boundary))
    quiet = np.flatnonzero((out_db <= out_limit) & (in_db <= in_limit))
    if at is not None:
        index, status = int(np.searchsorted(points, at)), "manual_override"
    elif at_boundary in quiet:
        index, status = at_boundary, "quiet_at_boundary"
    elif len(quiet):
        later = quiet[quiet > at_boundary]
        index = int(later[0] if len(later) else quiet[-1])
        status = "low_energy_handoff"
    else:
        # Use the worse of the two levels relative to its limit and penalize extra drift.
        risk = np.maximum(out_db - out_limit, in_db - in_limit)
        index = int(np.argmin(risk + 3 * np.abs(points - boundary) / rate))
        status = "fallback_no_shared_low_energy_interval"

    return int(points[index]), {
        "method": "Maximum stereo RMS of three 30 ms frames on each vocal's fade side",
        "status": status,
        "search_samples": [int(first), int(last)],
        "boundary_vocal_dbfs": [round(float(out_db[at_boundary]), 2), round(float(in_db[at_boundary]), 2)],
        "chosen_vocal_dbfs": [round(float(out_db[index]), 2), round(float(in_db[index]), 2)],
        "quiet_limits_dbfs": [round(out_limit, 2), round(in_limit, 2)],
        "review_recommended": index not in quiet,
    }
