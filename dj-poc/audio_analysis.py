"""Measure pulse, bar phase, harmony and section changes for the two-track DJ PoC."""

from __future__ import annotations

import os
import subprocess
import warnings
from functools import lru_cache
from pathlib import Path

import librosa
import numpy as np
from scipy.ndimage import median_filter
from scipy.signal import find_peaks

RATE = 22050
HOP = 220
NOTES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
KEY_PROFILES = (
    ("major", [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]),
    ("minor", [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]),
)


@lru_cache(maxsize=1)
def _model():
    import torch
    from beat_this.inference import Audio2Beats

    torch.set_num_threads(min(4, os.cpu_count() or 1))
    return Audio2Beats("final0", device="cpu", dbn=False)


def warm_model():
    """Open or fetch the pinned CPU beat tracker checkpoint."""
    _model()


def _decode(path):
    result = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-v",
            "error",
            "-xerror",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-ar",
            str(RATE),
            "-ac",
            "2",
            "-f",
            "f32le",
            "pipe:1",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
    )
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"Cannot decode {path.name}. {detail[-350:]}")
    stereo = np.frombuffer(result.stdout, dtype="<f4").reshape(-1, 2)
    if len(stereo) < RATE or not np.isfinite(stereo).all():
        raise ValueError(f"{path.name} needs at least one second of valid audio.")
    powers = np.mean(stereo**2, axis=0)
    if max(powers) < 1e-10:
        raise ValueError(f"{path.name} has no measurable audio.")
    mono = stereo.mean(axis=1)
    notes = []
    if np.mean(mono**2) < 0.015 * max(powers):
        mono = stereo[:, np.argmax(powers)].copy()
        notes.append(
            "Stereo downmix cancels strongly. Analysis used the louder channel."
        )
    if np.mean(np.abs(stereo) >= 0.9995) > 0.002:
        notes.append(
            "The source shows possible clipping. Lower output gain cannot repair it."
        )
    return mono, notes


def _timeline(events, duration):
    values = np.asarray(events, dtype=np.float64)
    return np.unique(values[np.isfinite(values) & (values >= 0) & (values < duration)])


def _min_lag(events, reference):
    right = np.searchsorted(reference, events)
    before = reference[np.maximum(0, right - 1)] - events
    after = reference[np.minimum(len(reference) - 1, right)] - events
    return np.where(np.abs(before) <= np.abs(after), before, after)


def _periodicity(onset):
    minimum = round(60 * RATE / (240 * HOP))
    maximum = min(len(onset) // 2, round(60 * RATE / (42 * HOP)))
    if maximum <= minimum:
        return np.zeros(1), None
    impulse = np.maximum(0, onset - np.median(onset))
    if np.max(impulse) < 1e-6:
        return np.zeros(1), None
    corr = librosa.autocorrelate(impulse - impulse.mean(), max_size=maximum + 1)
    corr /= max(corr[0], 1e-10)
    peaks, _ = find_peaks(corr[minimum:], prominence=0.04)
    strongest = (
        minimum + int(peaks[np.argmax(corr[minimum + peaks])]) if len(peaks) else None
    )
    strongest_bpm = (
        60 * RATE / (strongest * HOP) if strongest and corr[strongest] > 0.15 else None
    )
    return corr, strongest_bpm


def _period_score(corr, bpm):
    target = 60 * RATE / (bpm * HOP)
    lower = max(1, round(target * 0.96))
    upper = min(len(corr), round(target * 1.04) + 1)
    return float(max(0.0, np.max(corr[lower:upper]))) if upper > lower else 0.0


def _pulse(beats, downbeats, onset):
    corr, independent = _periodicity(onset)
    report = {
        "independent_period_bpm": round(independent, 3)
        if independent is not None
        else None,
        "half_double_ambiguous": False,
    }
    if len(beats) < 3:
        report["onset_support"] = 0.0
        return (
            independent,
            [],
            0.18 if independent is not None else 0.0,
            None,
            0.0,
            report,
        )
    lag = min(8, len(beats) - 1)
    period = float(np.median(beats[lag:] - beats[:-lag]) / lag)
    bpm = 60 / period
    alternatives = [bpm * factor for factor in (0.5, 2) if 42 <= bpm * factor <= 240]
    pulse = _period_score(corr, bpm)
    alias_scores = [_period_score(corr, option) for option in alternatives]
    ambiguous = any(score >= max(0.22, pulse - 0.10) for score in alias_scores)

    pulses, _ = find_peaks(
        onset, distance=7, prominence=max(0.12, float(np.percentile(onset, 90)) * 0.22)
    )
    supported = np.zeros(0)
    if len(pulses):
        offsets = _min_lag(beats, pulses * HOP / RATE)
        supported = offsets[np.abs(offsets) <= min(0.075, period * 0.16)]
    onset_support = len(supported) / len(beats)
    intervals = np.diff(beats)
    regular = float(np.mean(np.abs(intervals / period - 1) <= 0.12))
    confidence = min(1.0, len(beats) / 12) * (
        0.38 * regular + 0.40 * onset_support + 0.22 * pulse
    )

    meter, bar_support = None, 0.0
    indices = np.searchsorted(beats, downbeats - 0.025)
    counts = np.diff(indices)
    if len(counts) >= 2:
        modes, occurrences = np.unique(counts, return_counts=True)
        index = int(np.argmax(occurrences))
        proposed = int(modes[index])
        if 2 <= proposed <= 12 and occurrences[index] / len(counts) >= 0.6:
            meter = proposed
            phase = float(np.mean(np.abs(_min_lag(downbeats, beats)) <= 0.050))
            bar_support = float(occurrences[index] / len(counts) * phase)
    grid = confidence * (0.50 + 0.50 * bar_support)
    if ambiguous and meter is None:
        confidence *= 0.72
        grid *= 0.72
    report.update(
        half_double_ambiguous=ambiguous,
        periodicity_at_estimated_bpm=round(pulse, 3),
        alternative_periodicity={
            f"{tempo:.3f}": round(score, 3)
            for tempo, score in zip(alternatives, alias_scores, strict=True)
        },
        onset_support=round(onset_support, 3),
        typical_onset_offset_ms=round(float(np.median(supported)) * 1000, 1)
        if len(supported)
        else None,
        local_bpm_p10_p90=np.round(np.percentile(60 / intervals, [10, 90]), 2).tolist(),
        bar_support=round(bar_support, 3),
    )
    return bpm, alternatives, confidence, meter, grid, report


def _key(mono):
    hop = 512
    low_note = librosa.note_to_hz("C1")
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="n_fft=.* is too large.*")
        bins = np.abs(
            librosa.cqt(
                y=mono,
                sr=RATE,
                hop_length=hop,
                fmin=low_note,
                n_bins=5 * 36,
                bins_per_octave=36,
                tuning=None,
            )
        )
    raw = librosa.feature.chroma_cqt(
        C=bins, sr=RATE, fmin=low_note, hop_length=hop, norm=2
    )
    key, confidence = _score_key(raw.mean(axis=1))
    if confidence >= 0.32:
        return key, confidence

    # Suppress the recurring spectral floor and broad kick peaks in beat-heavy tracks.
    floor = np.quantile(bins, 0.25, axis=1)[:, None]
    contrast = bins / (median_filter(bins, size=(7, 1)) + 1e-8)
    focused = np.maximum(bins - floor, 0) * np.clip((contrast - 1.2) / 2, 0, 1)
    if focused.sum() < 0.006 * bins.sum():
        return None, confidence
    chroma = librosa.feature.chroma_cqt(
        C=focused, sr=RATE, fmin=low_note, hop_length=hop, norm=None
    )
    vector = chroma.mean(axis=1)
    key, confidence = _score_key(vector / max(1e-8, np.linalg.norm(vector)))
    return (key, confidence) if confidence >= 0.32 else (None, confidence)


def _score_key(vector):
    vector = vector - vector.mean()
    strength = np.linalg.norm(vector)
    if strength < 0.13:
        return None, 0.0
    scores = []
    for mode, profile in KEY_PROFILES:
        shape = np.asarray(profile) - np.mean(profile)
        scale = np.linalg.norm(shape) * strength
        scores.extend(
            (float(np.roll(shape, index) @ vector / scale), f"{note} {mode}")
            for index, note in enumerate(NOTES)
        )
    best, next_best = sorted(scores, reverse=True)[:2]
    if best[0] < 0.46:
        return None, 0.0
    confidence = np.clip((best[0] - next_best[0]) / 0.24, 0, 1)
    confidence *= np.clip((best[0] - 0.30) / 0.45, 0, 1) * min(1, strength / 0.40)
    return best[1], float(confidence)


def _bar_novelty(downbeats, duration, mel, onset):
    if len(downbeats) < 2:
        return [0.0] * len(downbeats)
    typical = float(np.median(np.diff(downbeats)))
    descriptors = []
    for start, end in zip(downbeats, [*downbeats[1:], duration], strict=True):
        lo = min(mel.shape[1] - 1, round(start * RATE / HOP))
        hi = min(mel.shape[1], max(lo + 1, round(end * RATE / HOP)))
        spectrum = mel[:, lo:hi].mean(axis=1)
        power = max(1e-10, float(spectrum.sum()))
        descriptors.append(
            (
                10 * np.log10(power),
                np.sqrt(spectrum / power),
                float(np.mean(onset[lo:hi])),
                end - start,
            )
        )
    onset_scale = max(0.2, float(np.percentile(onset, 90)))
    novelty = [0.0]
    for previous, current in zip(descriptors, descriptors[1:]):
        if current[3] < 0.55 * typical:
            novelty.append(0.0)
            continue
        level_change = min(1.0, float(abs(previous[0] - current[0])) / 12)
        timbre_change = min(1.0, float(np.linalg.norm(previous[1] - current[1])) / 0.85)
        onset_change = min(1.0, abs(previous[2] - current[2]) / onset_scale)
        novelty.append(
            round(0.34 * level_change + 0.50 * timbre_change + 0.16 * onset_change, 4)
        )
    return novelty


def analyze(path: Path) -> dict:
    """Decode one file and return measurements on its source clock."""
    mono, notes = _decode(Path(path))
    duration = len(mono) / RATE
    mel = librosa.feature.melspectrogram(
        y=mono, sr=RATE, n_fft=2048, hop_length=HOP, n_mels=48
    )
    onset = librosa.onset.onset_strength(
        S=librosa.power_to_db(mel), sr=RATE, hop_length=HOP
    )
    try:
        beats, downbeats = _model()(mono, RATE)
    except (ImportError, OSError, RuntimeError, ValueError) as error:
        beats, downbeats = [], []
        notes.append(
            f"Beat This failed ({type(error).__name__}). Only independent pulse evidence is available."
        )
    beats, downbeats = _timeline(beats, duration), _timeline(downbeats, duration)
    bpm, alternatives, confidence, meter, grid, pulse = _pulse(beats, downbeats, onset)
    tempo_range = pulse.get("local_bpm_p10_p90")
    if tempo_range and tempo_range[1] - tempo_range[0] > max(6, 0.11 * bpm):
        notes.append(
            "Local tempo varies. A constant stretch can drift over a long transition."
        )
    if pulse["half_double_ambiguous"]:
        notes.append(
            "The onset evidence also supports a half- or double-time pulse. Confirm the intended BPM."
        )
    if grid < 0.58:
        notes.append(
            "The estimated bar phase is uncertain. Supply a phrase start or audition the edit."
        )
    key, key_confidence = _key(mono)
    if key_confidence < 0.32:
        notes.append("Key is uncertain. Listen for harmonic clashes in the overlap.")
    return {
        "duration": round(duration, 6),
        "bpm": round(bpm, 3) if bpm is not None else None,
        "bpm_alternatives": [round(candidate, 3) for candidate in alternatives],
        "bpm_confidence": round(confidence, 3),
        "beats": np.round(beats, 5).tolist(),
        "downbeats": np.round(downbeats, 5).tolist(),
        "meter": meter,
        "grid_confidence": round(grid, 3),
        "key": key,
        "key_confidence": round(key_confidence, 3),
        "bar_novelty": _bar_novelty(downbeats, duration, mel, onset),
        "pulse_diagnostics": pulse,
        "warnings": notes,
    }
