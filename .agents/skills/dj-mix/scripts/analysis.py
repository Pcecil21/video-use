"""Cache measurements of local recordings and produce aligned, local audio stems."""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import subprocess
import tempfile
import warnings
from contextlib import ExitStack, closing
from functools import lru_cache
from hashlib import sha256 as hash_text
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

import numpy as np
from scipy.signal import butter, correlate, find_peaks, sosfilt

from common import SAMPLE_RATE, audio, run, sha256, tool, write_json

ANALYSIS_RATE = 22050


def edge_quiet_seconds(track, *, tail):
    """Measure sustained edge padding on both channels, retaining a short safety margin."""
    rate = 24000
    duration = track["duration"]
    scanned = 0.0
    while scanned < duration:
        span = min(12.0, duration - scanned)
        start = duration - scanned - span if tail else scanned
        pcm = audio(track["path"], rate=rate, start=max(0, start), duration=span)
        if tail:
            pcm = pcm[::-1]
        active = np.flatnonzero(np.max(np.abs(pcm), axis=1) > 10 ** (-45 / 20))
        if active.size:
            quiet = scanned + active[0] / rate
            return max(0.0, quiet - 0.025) if quiet >= 0.7 else 0.0
        scanned += span
    raise ValueError(f"No signal above -45 dBFS found in {track['path']} for a transition.")

HOP = 220
STEM_NAMES = ("drums", "bass", "other", "vocals")
STEM_MODEL = "torchAudio-HDEMUCS_HIGH_MUSDB_PLUS"
NOTES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
FLATS = {
    "Db": "C#",
    "Eb": "D#",
    "Gb": "F#",
    "Ab": "G#",
    "Bb": "A#",
    "Cb": "B",
    "Fb": "E",
}
PROFILE = np.asarray(
    [
        [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88],
        [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17],
    ]
)


def _rounded(values, digits=5):
    return np.round(np.asarray(values, dtype=np.float64), digits).tolist()


def _decibels(mean_square):
    return 10 * np.log10(np.maximum(1e-12, mean_square))


def _versions(packages):
    return ":".join(f"{package}={version(package)}" for package in packages)


@lru_cache(maxsize=1)
def _beat_model():
    import torch
    from beat_this.inference import Audio2Beats

    torch.set_num_threads(min(4, os.cpu_count() or 1))
    return Audio2Beats("final0", device="cpu", dbn=False)


@lru_cache(maxsize=1)
def _separator():
    import torch
    from torchaudio.pipelines import HDEMUCS_HIGH_MUSDB_PLUS

    torch.set_num_threads(min(4, os.cpu_count() or 1))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        model = HDEMUCS_HIGH_MUSDB_PLUS.get_model().cpu().eval()
    if tuple(model.sources) != STEM_NAMES:
        raise ValueError("The stem model returned an unsupported channel layout.")
    return model, HDEMUCS_HIGH_MUSDB_PLUS.sample_rate


def warm_models(include_separator: bool = True):
    """Fetch or open the pinned default model assets during explicit setup."""
    _beat_model()
    if include_separator:
        _separator()


def _probe(path):
    data = json.loads(
        run(
            [
                tool("ffprobe"),
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=codec_name,sample_rate,channels,bit_rate",
                "-of",
                "json",
                str(path),
            ]
        )
    )
    if not data.get("streams"):
        raise ValueError(f"No audio stream in {path.name}.")
    return data["streams"][0]


def _loudness(path):
    result = subprocess.run(
        [
            tool("ffmpeg"),
            "-hide_banner",
            "-nostdin",
            "-nostats",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-af",
            "ebur128=peak=none:framelog=verbose",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode:
        raise ValueError(
            f"Could not measure loudness for {path.name}: {result.stderr[-350:].strip()}"
        )
    summary = result.stderr.rsplit("Summary:", 1)[-1]
    match = re.search(r"\bI:\s*(-?\d+(?:\.\d+)?)\s+LUFS", summary)
    return float(match.group(1)) if match else None


def _pulse(beats, downbeats, onset_times, fallback):
    if len(beats) < 3:
        return None, [], None, 0.0, {"source": fallback, "onset_support": 0.0}
    lag = min(8, len(beats) - 1)
    tempo = float(60 * lag / np.median(beats[lag:] - beats[:-lag]))
    intervals = np.diff(beats)
    period = 60 / tempo
    aliases = [
        round(tempo * factor, 3) for factor in (0.5, 2) if 42 <= tempo * factor <= 230
    ]
    counts = np.diff(np.searchsorted(beats, downbeats - 0.015))
    if len(counts):
        modes, totals = np.unique(counts, return_counts=True)
        meter = int(modes[totals.argmax()])
        bar_regularity = float(totals.max() / len(counts)) if 2 <= meter <= 12 else 0.0
        if bar_regularity < 0.5:
            meter = None
    else:
        meter, bar_regularity = None, 0.0
    regular = float(np.mean(np.abs(intervals / period - 1) <= 0.12))
    supported = np.empty(0)
    if len(onset_times):
        right = np.searchsorted(onset_times, beats)
        before = onset_times[np.clip(right - 1, 0, len(onset_times) - 1)] - beats
        after = onset_times[np.clip(right, 0, len(onset_times) - 1)] - beats
        offsets = np.where(np.abs(before) <= np.abs(after), before, after)
        supported = offsets[np.abs(offsets) <= min(0.075, period * 0.16)]
    support = float(len(supported) / len(beats))
    # A steady pulse alone cannot establish the phase of a bar.
    confidence = min(1.0, len(beats) / 14) * (
        0.32 * regular + 0.34 * support + 0.34 * bar_regularity
    )
    if meter is None:
        confidence *= 0.85
    if not 42 <= tempo <= 230 or fallback != "Beat This final0":
        confidence *= 0.6
    diagnostics = {
        "source": fallback,
        "onset_support": round(support, 3),
        "onset_median_offset_ms": round(float(np.median(supported)) * 1000, 1)
        if len(supported)
        else None,
        "onset_p90_absolute_ms": round(
            float(np.percentile(np.abs(supported), 90)) * 1000, 1
        )
        if len(supported)
        else None,
        "bar_regularity": round(bar_regularity, 3),
        "local_bpm_p10_p90": _rounded(np.percentile(60 / intervals, [10, 90]), 2),
    }
    return round(tempo, 3), aliases, meter, round(confidence, 3), diagnostics


def _bass_tempo(mono):
    """Look for a corroborating steady pulse under bright syncopation."""
    count = len(mono) // HOP
    if len(mono) < ANALYSIS_RATE * 10:
        return None
    band = butter(2, (32, 150), fs=ANALYSIS_RATE, btype="bandpass", output="sos")
    bass = sosfilt(band, mono[: count * HOP]).reshape(count, HOP)
    rms = np.sqrt(np.mean(bass**2, axis=1))
    if np.percentile(rms, 95) < 1e-4:
        return None
    rise = np.maximum(0, np.diff(np.log1p(rms * 40), prepend=0))
    rise -= np.mean(rise)
    autocorrelation = correlate(rise, rise, method="fft")[count - 1 :]
    if autocorrelation[0] <= 1e-8:
        return None
    autocorrelation /= autocorrelation[0]
    samples_per_beat = 60 * ANALYSIS_RATE / HOP
    minimum, maximum = math.floor(samples_per_beat / 220), math.ceil(samples_per_beat / 45)
    peaks, _ = find_peaks(autocorrelation[: maximum + 1], distance=6, height=0.42)
    candidates = [int(i) for i in peaks if i >= minimum]
    if not candidates:
        return None
    best = max(candidates, key=lambda i: autocorrelation[i])
    # Favor the shorter pulse when a strong alternate is close to double time.
    for lag in candidates:
        if abs(best / lag - 2) < 0.055 and autocorrelation[lag] >= autocorrelation[best] * 0.73:
            best = lag
            break
    left, center, right = autocorrelation[best - 1 : best + 2]
    curvature = left - 2 * center + right
    offset = 0.5 * (left - right) / curvature if curvature < -1e-9 else 0.0
    return round(float(samples_per_beat / (best + offset)), 3)


def _chroma_profile(chroma):
    centered = chroma - chroma.mean()
    strength = float(np.linalg.norm(centered))
    if strength < 0.13:
        return None, 0.0
    scores = []
    for profile, mode in zip(PROFILE, ("major", "minor"), strict=True):
        shape = profile - profile.mean()
        scale = np.linalg.norm(shape) * strength
        scores.extend(
            (float(np.roll(shape, i) @ centered / scale), f"{note} {mode}")
            for i, note in enumerate(NOTES)
        )
    best, alternate = sorted(scores, reverse=True)[:2]
    confidence = np.clip((best[0] - alternate[0]) / 0.24, 0, 1)
    confidence *= np.clip((best[0] - 0.30) / 0.45, 0, 1) * min(1, strength / 0.40)
    return (best[1], round(float(confidence), 3)) if best[0] >= 0.46 else (None, 0.0)


def _key_at(chroma, start, end):
    return _chroma_profile(_pitch_classes(chroma, start, end))


def _pitch_classes(chroma, start, end):
    lo = min(chroma.shape[1] - 1, round(start * ANALYSIS_RATE / (HOP * 4)))
    hi = min(chroma.shape[1], max(lo + 1, round(end * ANALYSIS_RATE / (HOP * 4))))
    return chroma[:, lo:hi].mean(axis=1)


def _chord_windows(duration, beats, chroma):
    # Compare two-beat triads. Short-window pitches can be ambiguous in a full mix.
    split = np.unique(
        [0.0, *(beats[::2] if len(beats) >= 3 else np.arange(2, duration, 2)), duration]
    )
    windows = []
    for start, end in zip(split, split[1:]):
        if end - start < 0.25:
            continue
        vector = _pitch_classes(chroma, start, end)
        levels = sorted(
            (
                float(vector[[root, (root + interval) % 12, (root + 7) % 12]].sum()),
                root,
                mode,
            )
            for root in range(12)
            for mode, interval in (("major", 4), ("minor", 3))
        )
        (best, root, mode), (second, _, _) = levels[-1], levels[-2]
        confidence = min(1.0, max(0.0, (best - second) * 3))
        chord = f"{NOTES[root]} {mode}" if confidence >= 0.22 else None
        windows.append(
            {
                "start": round(float(start), 5),
                "end": round(float(end), 5),
                "chord": chord,
                "confidence": round(confidence, 3),
                "chroma": _rounded(vector, 3),
            }
        )
    return windows


def _describe_sections(duration, downbeats, peaks, energy, local_chroma):
    markers = {0.0: "intro"}
    if len(downbeats):
        # Rows on an eight-bar grid are candidates, with denser rows at detected changes.
        for index, time in enumerate(downbeats):
            if index % 8 == 0 and time < duration - 0.1:
                markers[round(float(time), 5)] = "phrase candidate"
    for index in peaks:
        time = (index + 1) / 2
        if len(downbeats):
            nearest = float(downbeats[np.argmin(np.abs(downbeats - time))])
            if abs(nearest - time) <= 1.0:
                time = nearest
        if time >= 1 and time < duration - 0.1:
            markers[round(time, 5)] = "section change"
    if len(downbeats) >= 4:
        outro = float(downbeats[-min(8, len(downbeats))])
        if outro > duration / 2:
            markers[round(outro, 5)] = "outro candidate"
    return [
        _section(time, label, energy, local_chroma, duration)
        for time, label in sorted(markers.items())
    ]


def _section(time, label, energy, local_chroma, duration):
    start = min(len(energy) - 1, round(time * 2))
    nearby = float(np.mean(energy[start : start + 8]))
    key, confidence = _key_at(local_chroma, time, min(duration, time + 9))
    return {
        "time": time,
        "label": label,
        "energy": round(nearby, 3),
        "key": key,
        "key_confidence": confidence,
    }


def _times(values, duration, label):
    try:
        times = [float(value) for value in values]
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must contain times in seconds.") from exc
    if any(not math.isfinite(value) or not 0 <= value <= duration for value in times):
        raise ValueError(f"{label} must be inside the decoded recording.")
    if any(right <= left for left, right in zip(times, times[1:])):
        raise ValueError(f"{label} must be strictly increasing.")
    return times


def _canonical_key(value):
    if value is None:
        return None
    text = str(value).strip().replace("♯", "#").replace("♭", "b")
    match = re.fullmatch(r"([A-Ga-g])([#b]?)\s*(major|minor|maj|min|m)?", text, re.I)
    if not match:
        raise ValueError("Use a key like 'F# minor' or 'Bb major'.")
    note = match[1].upper() + match[2].lower()
    note = FLATS.get(note, {"E#": "F", "B#": "C"}.get(note, note))
    if note not in NOTES:
        raise ValueError(f"Unsupported key {value!r}.")
    mode = "minor" if (match[3] or "").lower() in ("minor", "min", "m") else "major"
    return f"{note} {mode}"


def _apply_annotations(track, annotation):
    if annotation is None:
        return track
    if not isinstance(annotation, dict):
        raise ValueError("Track annotations must contain an object per audio file.")
    if not annotation:
        return track
    duration = track["duration"]
    manual = sorted(annotation.keys())
    for field in ("beats", "downbeats"):
        if field in annotation:
            track[field] = _times(annotation[field], duration, field)
    if "key" in annotation:
        track["key"] = _canonical_key(annotation["key"])
        track["key_confidence"] = 1.0 if track["key"] is not None else 0.0
    if "meter" in annotation:
        meter = int(annotation["meter"])
        if not 2 <= meter <= 12 or meter != float(annotation["meter"]):
            raise ValueError("Meter must be an integer from 2 to 12 beats per bar.")
        track["meter"] = meter
    if "bpm" in annotation or "downbeat" in annotation:
        bpm = float(annotation.get("bpm", track["bpm"] or 0))
        if not math.isfinite(bpm) or not 15 <= bpm <= 350:
            raise ValueError(
                "A beat grid needs an explicit or estimated BPM from 15 to 350."
            )
        interval = 60 / bpm
        origin = float(annotation.get("downbeat", next(iter(track["downbeats"]), 0.0)))
        if not math.isfinite(origin) or not 0 <= origin <= duration:
            raise ValueError("Downbeat must be inside the decoded recording.")
        meter = track["meter"] or 4
        if "beats" not in annotation:
            track["beats"] = _rounded(np.arange(origin % interval, duration, interval))
        if "downbeats" not in annotation:
            step = interval * meter
            track["downbeats"] = _rounded(np.arange(origin % step, duration, step))
        track["bpm"] = bpm
        track["bpm_alternatives"] = [
            round(bpm * f, 3) for f in (0.5, 2) if 42 <= bpm * f <= 230
        ]
        track["meter"] = meter
        track["grid_confidence"] = (
            1.0 if "downbeat" in annotation or "downbeats" in annotation else 0.76
        )
        track["grid_diagnostics"] = {
            "source": "user grid",
            "downbeat_reference": origin,
        }
        track["tempo_span"] = (
            [bpm, bpm] if "beats" not in annotation else _tempo_span(track["beats"])
        )
    elif "beats" in annotation or "downbeats" in annotation:
        beats, downs = np.asarray(track["beats"]), np.asarray(track["downbeats"])
        bpm, aliases, meter, _, _ = _pulse(beats, downs, np.empty(0), "user grid")
        track["bpm"], track["bpm_alternatives"] = bpm, aliases
        track["meter"] = track["meter"] if "meter" in annotation else meter
        track["grid_confidence"] = (
            1.0 if "beats" in annotation and "downbeats" in annotation else 0.74
        )
        track["grid_diagnostics"] = {"source": "user timing anchors"}
        track["tempo_span"] = _tempo_span(track["beats"])
    elif "meter" in annotation and track["beats"] and track["downbeats"]:
        first = next(iter(track["downbeats"]))
        phase = (
            min(
                range(len(track["beats"])), key=lambda i: abs(track["beats"][i] - first)
            )
            % track["meter"]
        )
        track["downbeats"] = track["beats"][phase :: track["meter"]]
    if "key" in annotation:
        for section in track["sections"]:
            section["key"], section["key_confidence"] = (
                track["key"],
                track["key_confidence"],
            )
    anchor_data = annotation.get("sections", annotation.get("phrase_anchors"))
    if anchor_data is not None:
        anchors = [
            dict(item) if isinstance(item, dict) else {"time": item}
            for item in anchor_data
        ]
        times = _times(
            (item.get("time", item.get("seconds")) for item in anchors),
            duration,
            "Sections",
        )
        sections = {section["time"]: section for section in track["sections"]}
        for time, anchor in zip(times, anchors, strict=True):
            near = min(track["sections"], key=lambda item: abs(item["time"] - time))
            near_energy = float(anchor.get("energy", near["energy"]))
            if not 0 <= near_energy <= 1:
                raise ValueError("Section energy must be between zero and one.")
            sections[time] = {
                "time": time,
                "energy": near_energy,
                "key": _canonical_key(anchor["key"])
                if "key" in anchor
                else near["key"],
                "label": str(anchor.get("label", "user phrase anchor")),
            }
        track["sections"] = [sections[time] for time in sorted(sections)]
    track["annotations"] = manual
    if track["grid_confidence"] >= 0.65 and any(
        field in annotation for field in ("bpm", "downbeat", "beats", "downbeats")
    ):
        track["warnings"] = [
            note for note in track["warnings"]
            if not note.startswith(("Beat-grid", "Steady bass transients supplied"))
        ]
    if "key" in annotation:
        track["warnings"] = [
            note for note in track["warnings"] if not note.startswith("Key ")
        ]
    return track


def _tempo_span(beats):
    return (
        _rounded(np.percentile(60 / np.diff(beats), [10, 90]), 2)
        if len(beats) > 1
        else []
    )


def _analyze(path):
    import librosa

    stream = _probe(path)
    wave = audio(path, rate=ANALYSIS_RATE, channels=2)
    duration = len(wave) / ANALYSIS_RATE
    if duration < 0.25:
        raise ValueError("Audio is shorter than a quarter second.")
    if not np.isfinite(wave).all() or np.max(np.abs(wave)) <= 1e-6:
        raise ValueError("The source is silent or contains invalid samples.")
    notes = []
    samplerate, bitrate, channels = (
        int(value) if (value := str(stream.get(field, ""))).isdecimal() else 0
        for field in ("sample_rate", "bit_rate", "channels")
    )
    if samplerate and samplerate < 32000:
        notes.append(
            f"Source sample rate is {samplerate} Hz. Conversion cannot restore missing detail."
        )
    if stream.get("codec_name") in {
        "mp3",
        "aac",
        "opus",
        "vorbis",
    } and 0 < bitrate < 48000 * max(1, channels):
        notes.append(
            f"Source has a low lossy bit rate ({bitrate // 1000} kbps). Check the mix for artifacts."
        )
    if np.mean(np.abs(wave) >= 0.9995) >= 0.002:
        notes.append(
            "Possible full-scale clipping in the source. Extra headroom cannot repair this distortion."
        )
    mono = wave.mean(axis=1)
    if np.mean(mono**2) < 0.015 * np.mean(wave**2):
        mono = wave[:, int(np.argmax(np.mean(wave**2, axis=0)))].copy()
        notes.append(
            "Strong stereo cancellation. Beat and key analysis used one channel."
        )
    count = int(math.ceil(duration * 2))
    db = np.asarray(
        [
            float(
                _decibels(
                    np.mean(
                        wave[
                            round(i * ANALYSIS_RATE / 2) : round(
                                (i + 1) * ANALYSIS_RATE / 2
                            )
                        ]
                        ** 2
                    )
                )
            )
            for i in range(count)
        ]
    )
    del wave
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="n_fft=.* is too large.*")
        onset = librosa.onset.onset_strength(y=mono, sr=ANALYSIS_RATE, hop_length=HOP)
        # CQT needs a hop that permits octave-wise downsampling.
        chroma = librosa.feature.chroma_cqt(
            y=mono,
            sr=ANALYSIS_RATE,
            hop_length=HOP * 4,
            n_octaves=5,
            norm=2,
        )
    peak_frames, _ = find_peaks(
        onset, distance=7, prominence=max(0.12, float(np.percentile(onset, 90)) * 0.22)
    )
    onset_times = peak_frames * HOP / ANALYSIS_RATE
    beat_source = "Beat This final0"
    try:
        beats, downbeats = _beat_model()(mono, ANALYSIS_RATE)
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        beat_source = "librosa beat-only fallback"
        notes.append(
            f"Beat This was unavailable. Beat-only fallback has no estimated downbeats ({type(exc).__name__})."
        )
        _, beats = librosa.beat.beat_track(
            onset_envelope=onset, sr=ANALYSIS_RATE, hop_length=HOP, units="time"
        )
        downbeats = []
    beats = np.unique(np.clip(beats, 0.0, duration)).astype(np.float64)
    downbeats = np.unique(np.clip(downbeats, 0.0, duration)).astype(np.float64)
    bpm, alternatives, meter, grid, grid_info = _pulse(
        beats, downbeats, onset_times, beat_source
    )
    grid_info["beat_model_available"] = beat_source == "Beat This final0"
    bass_tempo = _bass_tempo(mono)
    if bass_tempo is not None:
        grid_info["bass_transient_bpm"] = bass_tempo
        if grid < 0.60 and (not bpm or abs(bpm / bass_tempo - 1) > 0.05):
            bpm, meter = bass_tempo, None
            alternatives = [round(bpm * factor, 3) for factor in (0.5, 2) if 42 <= bpm * factor <= 230]
            beats, downbeats = [], []
            grid = min(grid, 0.39)
            grid_info["source"] = "Bass-transient tempo fallback"
            grid_info["local_bpm_p10_p90"] = []
            notes.append("Steady bass transients supplied the BPM. Confirm bar positions before a long blend.")
        elif bpm and abs(bpm / bass_tempo - 2) <= 0.05:
            alternatives = [bass_tempo if abs(alt / bass_tempo - 1) < 0.04 else alt for alt in alternatives]
    if grid < 0.65:
        notes.append(
            "Beat-grid or bar phase is uncertain. Audition joins or supply a beat grid."
        )
    elif grid_info["local_bpm_p10_p90"][1] - grid_info["local_bpm_p10_p90"][0] > max(
        5, 0.10 * bpm
    ):
        notes.append(
            "Local tempo varies. Use multiple timing anchors for a sustained blend."
        )
    key, key_confidence = _key_at(chroma, 0, duration)
    if key_confidence < 0.32:
        notes.append(
            "Key estimate is uncertain. Check harmony within the actual overlap."
        )
    loudness = _loudness(path)
    low, high = np.percentile(db, [15, 90])
    density = np.histogram(onset_times, bins=np.arange(count + 1) / 2)[0]
    energy = (
        0.45 * np.clip((db - low) / max(10, high - low), 0, 1)
        + 0.35 * np.clip((db + 42) / 34, 0, 1)
        + 0.20 * np.clip(density / 4, 0, 1)
    )
    novelty = np.asarray(
        [
            abs(np.mean(energy[max(0, i - 4) : i]) - np.mean(energy[i : i + 4]))
            for i in range(1, count)
        ]
    )
    changes, _ = find_peaks(novelty, distance=8, prominence=0.16)
    information = {
        "duration": round(duration, 6),
        "bpm": bpm,
        "bpm_alternatives": alternatives,
        "beats": _rounded(beats),
        "downbeats": _rounded(downbeats),
        "meter": meter,
        "grid_confidence": grid,
        "key": key,
        "key_confidence": key_confidence,
        "sections": _describe_sections(duration, downbeats, changes, energy, chroma),
        "energy": round(float(np.median(energy)), 3),
        "lufs": loudness,
        "warnings": notes,
        "grid_diagnostics": grid_info,
        "source_audio": stream,
        "tempo_span": grid_info.get("local_bpm_p10_p90", []),
        "chord_windows": _chord_windows(duration, beats, chroma),
    }
    return information


def _identity(path):
    before = path.stat()
    digest = sha256(path)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError(f"Source changed while reading {path.name}.")
    return digest, (after.st_size, after.st_mtime_ns)


def _verify_unchanged(path, expected):
    now = path.stat()
    if (now.st_size, now.st_mtime_ns) != expected:
        raise ValueError(f"Source changed while processing {path.name}.")


def analyze(path: Path, cache: Path, annotation: dict | None = None) -> dict:
    """Return track-level analysis, measured once per file contents and analyzer version."""
    path = Path(path).resolve(strict=True)
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    digest, stamp = _identity(path)
    release = "4:" + _versions(("beat-this", "torch", "librosa", "numpy"))
    with closing(sqlite3.connect(cache / "analysis.sqlite3", timeout=60)) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS analyses (sha256 TEXT, version TEXT, data TEXT, PRIMARY KEY (sha256,version))"
        )
        entry = db.execute(
            "SELECT data FROM analyses WHERE sha256=? AND version=?", (digest, release)
        ).fetchone()
        if entry:
            features = json.loads(entry[0])
        else:
            features = _analyze(path)
            _verify_unchanged(path, stamp)
            # Don't permanently cache an environmental downgrade.
            if features["grid_diagnostics"]["beat_model_available"]:
                with db:
                    db.execute(
                        "INSERT OR IGNORE INTO analyses (sha256,version,data) VALUES(?,?,?)",
                        (
                            digest,
                            release,
                            json.dumps(features, ensure_ascii=False, allow_nan=False),
                        ),
                    )
    _verify_unchanged(path, stamp)
    return _apply_annotations(
        {"path": str(path), "sha256": digest, **features}, annotation
    )


def _pcm_file(origin, target, rate, frames=None):
    args = [
        tool("ffmpeg"),
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-xerror",
        "-y",
        "-i",
        str(origin),
        "-map",
        "0:a:0",
        "-vn",
        "-ar",
        str(rate),
        "-ac",
        "2",
    ]
    if frames is not None:
        args += ["-af", f"aresample={rate},apad,atrim=end_sample={frames}"]
    run([*args, "-c:a", "pcm_f32le", str(target)])


def _stem_cache_hit(manifest, digest, weights):
    import soundfile as sf

    try:
        receipt = json.loads(manifest.read_text(encoding="utf-8"))
        if (
            receipt["sha256"] != digest
            or receipt["model"] != STEM_MODEL
            or receipt["weights_sha256"] != weights
            or set(receipt["stems"]) != set(STEM_NAMES) | {"instrumental"}
        ):
            return None
        for name, filename in receipt["stems"].items():
            path = Path(filename).resolve()
            if not path.is_relative_to(manifest.parent.resolve()):
                return None
            metadata = sf.info(path)
            if (
                metadata.frames != receipt["frames"]
                or metadata.samplerate != SAMPLE_RATE
                or metadata.channels != 2
                or sha256(path) != receipt["stem_hashes"][name]
            ):
                return None
        return receipt
    except (OSError, ValueError, KeyError, RuntimeError, TypeError, AttributeError):
        return None
    return None


def _separate_blocks(model, source, destinations, rate):
    import torch

    hop = 9 * rate
    overlap = rate
    reference_power, error_power, vocal_overlap = (0.0,) * 3
    component_power = {name: 0.0 for name in destinations}
    prev = None
    fade = np.arange(overlap, dtype=np.float32) / overlap
    with torch.inference_mode():
        for start in range(0, len(source), hop):
            source.seek(start)
            mix = source.read(hop + overlap, dtype="float32", always_2d=True)
            if len(mix) == 0:
                break
            scale = float(np.sqrt(np.mean(mix**2)))
            if scale < 1e-7:
                estimates = np.zeros((4, len(mix), 2), dtype=np.float32)
            else:
                signal = torch.from_numpy(np.ascontiguousarray(mix.T / scale))
                padded = torch.nn.functional.pad(
                    signal, (0, max(0, hop + overlap - signal.shape[-1]))
                )
                prediction = model(padded[None])[0, :, :, : len(mix)]
                estimates = prediction.permute(0, 2, 1).numpy() * scale
            if prev is not None:
                count = len(prev[0])
                estimates[:, :count] = (
                    prev * (1 - fade[:count, None])
                    + estimates[:, :count] * fade[:count, None]
                )
            final = start + len(mix) >= len(source)
            count = len(mix) if final else hop
            prev = estimates[:, count:]
            committed = estimates[:, :count]
            if not np.isfinite(committed).all():
                raise ValueError("Stem separation returned non-finite audio.")
            instrumental = committed[:3].sum(axis=0)
            vocals = committed[3]
            for name, values in zip(STEM_NAMES, committed, strict=True):
                destinations[name].write(values)
                component_power[name] += float(np.sum(values**2, dtype=np.float64))
            destinations["instrumental"].write(instrumental)
            component_power["instrumental"] += float(
                np.sum(instrumental**2, dtype=np.float64)
            )
            reference = mix[:count]
            reference_power += float(np.sum(reference**2, dtype=np.float64))
            error_power += float(
                np.sum((instrumental + vocals - reference) ** 2, dtype=np.float64)
            )
            vocal_overlap += float(np.sum(vocals * instrumental, dtype=np.float64))
            if final:
                break
    relative = {
        name: round(float(_decibels(power / max(1e-12, reference_power))), 2)
        for name, power in component_power.items()
    }
    return {
        "reconstruction_error_db": round(
            float(_decibels(error_power / max(1e-12, reference_power))), 2
        ),
        "vocals_to_source_db": relative["vocals"],
        "stem_to_source_db": relative,
        "vocal_instrumental_correlation": round(
            vocal_overlap
            / max(
                1e-12,
                math.sqrt(component_power["vocals"] * component_power["instrumental"]),
            ),
            4,
        ),
    }


def stem_warnings(metrics, quality, roles):
    """Describe problems for the stems the edit actually uses."""
    notes = ["Estimated stems can retain bleed, reverb or artifacts. Audition the isolated passage."]
    if metrics["reconstruction_error_db"] > -12:
        notes.append("The separated stems differ substantially from the original when summed.")
    if "vocals" in roles and metrics["vocals_to_source_db"] < -30:
        notes.append("The extracted vocal is very quiet. The requested section may need a clean acapella.")
    if {"vocals", "instrumental"}.intersection(roles) and abs(metrics["vocal_instrumental_correlation"]) > 0.45:
        notes.append("The vocal and backing share a strong waveform component. Check for bleed.")
    for name in roles:
        finding = quality.get(name, {})
        if finding.get("status") == "unusable":
            notes.append(f"{name.capitalize()} stem flagged unusable. {finding['reason']}")
    return notes


def separate(path: Path, cache: Path) -> dict:
    """Use a pinned four-stem Hybrid Demucs bundle, preserving the decoded source clock."""
    import soundfile as sf
    import torch
    from filelock import FileLock

    path = Path(path).resolve(strict=True)
    digest, stamp = _identity(path)
    cache_version = _versions(("torch", "torchaudio"))
    checkpoint = (
        Path(torch.hub.get_dir()) / "torchaudio" / "models" / "hdemucs_high_trained.pt"
    )
    if not checkpoint.is_file():
        _separator()
    weights = sha256(checkpoint)
    stem_id = hash_text(f"{digest}:{weights}:{cache_version}:2".encode()).hexdigest()
    stem_root = Path(cache).resolve() / "stems" / stem_id
    stem_root.mkdir(parents=True, exist_ok=True)
    manifest = stem_root / "stems.json"
    with FileLock(stem_root / ".lock", timeout=600):
        hit = _stem_cache_hit(manifest, digest, weights)
        if hit:
            _verify_unchanged(path, stamp)
            return {**hit, "source": str(path)}
        model, rate = _separator()
        names = (*STEM_NAMES, "instrumental")
        with tempfile.TemporaryDirectory(dir=stem_root) as temp_dir:
            scratch = Path(temp_dir)
            _pcm_file(path, scratch / "original.wav", SAMPLE_RATE)
            frames = sf.info(scratch / "original.wav").frames
            if frames < SAMPLE_RATE // 4:
                raise ValueError("Source is too short for stem separation.")
            _pcm_file(scratch / "original.wav", scratch / "model-input.wav", rate)
            with ExitStack() as handles:
                input_file = handles.enter_context(
                    sf.SoundFile(scratch / "model-input.wav")
                )
                outputs = {
                    name: handles.enter_context(
                        sf.SoundFile(
                            scratch / f"model-{name}.wav", "w", rate, 2, "FLOAT"
                        )
                    )
                    for name in names
                }
                metrics = _separate_blocks(model, input_file, outputs, rate)
                if any(handle.tell() != len(input_file) for handle in outputs.values()):
                    raise ValueError("Stem separation had a timing mismatch.")
            rendered = scratch / "rendered"
            rendered.mkdir()
            for name in names:
                _pcm_file(
                    scratch / f"model-{name}.wav",
                    rendered / f"{name}.wav",
                    SAMPLE_RATE,
                    frames,
                )
                if sf.info(rendered / f"{name}.wav").frames != frames:
                    raise ValueError(
                        f"{name} stem length differs from the input track."
                    )
            _verify_unchanged(path, stamp)
            hashes = {name: sha256(rendered / f"{name}.wav") for name in names}
            published = stem_root / uuid4().hex[:12]
            rendered.rename(published)
        quality = {}
        for name, db in metrics["stem_to_source_db"].items():
            if db < -45:
                reason = "Estimated stem was effectively silent compared with the full source."
            elif metrics["reconstruction_error_db"] > -6:
                reason = "Combined stems deviate strongly from the source waveform."
            else:
                reason = None
            if reason:
                quality[name] = {"status": "unusable", "reason": reason}
            else:
                quality[name] = {
                    "status": "review",
                    "reason": "Check the extracted passage by ear.",
                }
        result = {
            "source": str(path),
            "sha256": digest,
            "model": STEM_MODEL,
            "weights_sha256": weights,
            "model_packages": cache_version,
            "duration": frames / SAMPLE_RATE,
            "frames": frames,
            "sample_rate": SAMPLE_RATE,
            "stems": {name: str(published / f"{name}.wav") for name in names},
            "stem_hashes": hashes,
            "diagnostics": metrics,
            "stem_quality": quality,
            "warnings": stem_warnings(metrics, quality, names),
        }
        write_json(manifest, result)
    return result
