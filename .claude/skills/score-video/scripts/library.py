"""Audio-only music analysis. SQLite caches complete tracks and groups paths by content."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from contextlib import closing
from functools import lru_cache
from importlib.metadata import version
from pathlib import Path

import librosa
import numpy as np
from scipy.signal import find_peaks

from media import digest, excluded_recordings, identity, levels, read_pcm

ANALYSIS_RATE = 22050
HOP = 512
MODEL = "laion/larger_clap_music_and_speech"
REVISION = "195c3a3e68faebb3e2088b9a79e79b43ddbda76b"
FORMATS = {".mp3", ".wav", ".aif", ".aiff", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wma", ".alac"}
LABELS = [
    "sparse restrained piano",
    "warm intimate acoustic strings",
    "sustained unresolved ambient pad",
    "dark tense low drone",
    "driving punchy drums",
    "bright triumphant orchestral music",
    "playful light acoustic music",
    "somber solo melody",
    "energetic electronic instrumental",
    "human singing with lyrics",
    "solo spoken words or narration",
    "instrumental music without vocals",
]
NOTES = "C C# D D# E F F# G G# A A# B".split()


def signature():
    return identity(
        [
            "features-5",
            MODEL,
            REVISION,
            "beat_this-final0",
            ANALYSIS_RATE,
            HOP,
            {d: version(d) for d in ("librosa", "transformers", "torch", "beat-this", "numpy")},
        ]
    )


def default_db():
    return (
        Path(os.environ.get("LOCALAPPDATA", Path.home() / ".cache")) / "score-video" / "library.sqlite3"
    )


def unit(x):
    x = np.asarray(x)
    return x / np.maximum(np.linalg.norm(x, axis=-1, keepdims=True), 1e-9)


def rounded(x, precision=4):
    return np.round(np.asarray(x, dtype="float64"), precision).tolist()


@lru_cache(maxsize=1)
def clap():
    import torch
    from huggingface_hub import snapshot_download
    from huggingface_hub.errors import LocalEntryNotFoundError
    from transformers import ClapModel, ClapProcessor

    torch.set_num_threads(min(4, os.cpu_count() or 1))
    try:
        folder = snapshot_download(MODEL, revision=REVISION, local_files_only=True)
        if not (Path(folder) / "pytorch_model.bin").is_file():
            folder = None
    except LocalEntryNotFoundError:
        folder = None
    if folder is None:
        folder = snapshot_download(MODEL, revision=REVISION, ignore_patterns=["*.md", ".gitattributes"])
    processor = ClapProcessor.from_pretrained(folder, local_files_only=True)
    model = ClapModel.from_pretrained(folder, local_files_only=True).eval()
    return processor, model


def encode_text(texts):
    import torch

    processor, model = clap()
    tokens = processor.tokenizer(list(texts), padding=True, truncation=True, return_tensors="pt")
    with torch.inference_mode():
        return unit(model.get_text_features(**tokens).cpu().numpy())


@lru_cache(maxsize=1)
def beat_model():
    import torch
    from beat_this.inference import Audio2Beats

    torch.set_num_threads(min(4, os.cpu_count() or 1))
    return Audio2Beats("final0", device="cpu", dbn=False)


@lru_cache(maxsize=1)
def label_vectors():
    return encode_text(LABELS)


def music_windows(y, duration):
    import torch

    processor, model = clap()
    starts = list(np.arange(0, max(0, duration - 10), 5.0)) + [max(0, duration - 10)]
    windows = []
    for i in range(0, len(starts), 4):
        batch = starts[i : i + 4]
        waves = [
            librosa.resample(
                y[round(t * ANALYSIS_RATE) : round((t + 10) * ANALYSIS_RATE)],
                orig_sr=ANALYSIS_RATE,
                target_sr=48000,
            )[:480000]
            for t in batch
        ]
        data = processor.feature_extractor(waves, sampling_rate=48000, return_tensors="pt")
        with torch.inference_mode():
            vectors = unit(model.get_audio_features(**data).cpu().numpy())
        for t, vec in zip(batch, vectors):
            scores = vec @ label_vectors().T
            top = np.argsort(scores)[-3:][::-1]
            voice_margin = max(scores[-3:-1]) - scores[-1]
            windows.append(
                {
                    "start": round(t, 5),
                    "end": round(min(t + 10, duration), 5),
                    "embedding": rounded(vec, 5),
                    "labels": [LABELS[j] for j in top],
                    "voice": round(float(1 / (1 + np.exp(-14 * voice_margin))), 3),
                }
            )
    return windows


def key_estimate(chroma):
    profiles = np.array(
        [
            [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88],
            [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17],
        ]
    )
    vector = unit(chroma - np.mean(chroma))
    scored = sorted(
        (
            (float(unit(np.roll(p - p.mean(), k)) @ vector), f"{NOTES[k]} {mode}")
            for p, mode in zip(profiles, ("major", "minor"))
            for k in range(12)
        ),
        reverse=True,
    )
    return {
        "key": scored[0][1],
        "runner_up": scored[1][1],
        "margin": round(scored[0][0] - scored[1][0], 3),
    }


def loop_options(bars, profile, duration):
    """Compare real bar boundaries; repeated harmony alone is insufficient."""
    options = []
    for i, t in enumerate(bars):
        for length in (2, 4, 8):
            if i + length >= len(bars):
                continue
            end = bars[i + length]
            if min(end - t, duration - end) < 0.35:
                continue
            a, b = (profile[min(int(s * 2), len(profile) - 1)] for s in (t, end))
            cost = abs(a["energy"] - b["energy"]) + abs(a["brightness"] - b["brightness"])
            cost += 1 - float(unit(a["chroma"]) @ unit(b["chroma"]))
            if cost < 0.42:
                options.append({"start": round(t, 5), "end": round(end, 5), "cost": round(cost, 3)})
    return sorted(options, key=lambda o: o["cost"])[:16]


def analyze(path):
    wave = read_pcm(path, ANALYSIS_RATE, 2)
    if len(wave) < ANALYSIS_RATE // 2:
        raise ValueError("Recording shorter than half a second")
    y = wave.mean(axis=1)
    dur = len(y) / ANALYSIS_RATE
    if np.max(np.abs(wave)) < 1e-6:
        raise ValueError("Silent recording")
    beats, bars = beat_model()(y, ANALYSIS_RATE)
    beats, bars = np.asarray(beats), np.asarray(bars)
    mag = np.abs(librosa.stft(y, n_fft=2048, hop_length=HOP))
    pitch = librosa.feature.chroma_stft(S=mag**2, sr=ANALYSIS_RATE, hop_length=HOP)
    flux = np.maximum(np.diff(np.log1p(mag), axis=1, prepend=np.log1p(mag[:, :1])), 0).mean(axis=0)
    scale = max(np.percentile(flux, 95), 1e-7)
    bright = librosa.feature.spectral_centroid(S=mag, sr=ANALYSIS_RATE)[0]
    freqs = librosa.fft_frequencies(sr=ANALYSIS_RATE, n_fft=2048)
    bass = mag[freqs < 160].sum(axis=0) / np.maximum(mag.sum(axis=0), 1e-8)
    profile = []
    for start in np.arange(0, dur, 0.5):
        sample = wave[round(start * ANALYSIS_RATE) : round((start + 0.5) * ANALYSIS_RATE)]
        idx = slice(
            int(start * ANALYSIS_RATE / HOP),
            max(int(start * ANALYSIS_RATE / HOP) + 1, round((start + 0.5) * ANALYSIS_RATE / HOP)),
        )
        rms = float(np.sqrt(np.mean(sample**2)))
        profile.append(
            {
                "db": round(20 * np.log10(max(1e-6, rms)), 2),
                "brightness": round(float(min(1, bright[idx].mean() / 5000)), 3),
                "bass": round(float(bass[idx].mean()), 3),
                "width": round(
                    float(np.sqrt(np.mean((sample[:, 0] - sample[:, 1]) ** 2)) / max(rms * 2, 1e-8)), 3
                ),
                "attack": round(float(min(1, flux[idx].mean() / scale)), 3),
                "chroma": rounded(unit(pitch[:, idx].mean(axis=1)), 3),
            }
        )
    db = np.array([p["db"] for p in profile])
    low, high = np.percentile(db, [10, 95])
    for p in profile:
        relative = np.clip((p["db"] - low) / max(8, high - low), 0, 1)
        absolute = np.clip((p["db"] + 48) / 42, 0, 1)
        p["energy"] = round(
            float(0.35 * relative + 0.2 * absolute + 0.32 * p["attack"] + 0.13 * p["brightness"]), 3
        )
    features = np.array([[p["energy"], p["brightness"], p["bass"], *p["chroma"]] for p in profile])
    novelty = np.array(
        [
            np.linalg.norm(features[max(0, i - 4) : i].mean(axis=0) - features[i : i + 4].mean(axis=0))
            for i in range(1, len(features))
        ]
    )
    peaks = find_peaks(novelty, distance=6, prominence=0.13)[0]
    sections = [0.0]
    for index in peaks:
        t = (index + 1) * 0.5
        nearby = bars[np.abs(bars - t) < 0.8]
        sections.append(float(nearby[np.argmin(abs(nearby - t))]) if len(nearby) else t)
    accent_idx = find_peaks(
        flux, distance=max(1, round(0.18 * ANALYSIS_RATE / HOP)), prominence=max(scale * 0.27, 1e-6)
    )[0]
    accents = [
        {
            "t": round(float(i * HOP / ANALYSIS_RATE), 5),
            "strength": round(float(min(1, flux[i] / scale)), 3),
        }
        for i in accent_idx
    ]
    intervals = np.diff(beats)
    bpm = 60 / np.median(intervals) if len(intervals) else 0
    grid = float(np.mean(abs(intervals - np.median(intervals)) < 0.07)) if len(intervals) >= 3 else 0
    support = (
        np.mean([np.min(np.abs(accent_idx * HOP / ANALYSIS_RATE - t)) < 0.09 for t in beats])
        if len(beats) and len(accent_idx)
        else 0
    )
    grid = round(float(grid * (0.35 + 0.65 * support)), 3)
    sparse_meter = bool(bpm and (bpm < 45 or bpm > 225))
    if sparse_meter:
        grid *= 0.4
    bar_counts = np.diff(np.searchsorted(beats, bars))
    meter = int(np.median(bar_counts)) if len(bar_counts) else None
    if len(beats) >= 9:
        # Compare four-beat contexts on either side of each candidate downbeat.
        bar_scores = []
        for t in bars:
            k = int(np.searchsorted(beats, t))
            if k >= 4 and k + 4 < len(beats):
                a, b, c = (round(v * ANALYSIS_RATE / HOP) for v in (beats[k - 4], t, beats[k + 4]))
                if a < b < c:
                    change = np.linalg.norm(
                        unit(pitch[:, a:b].mean(axis=1)) - unit(pitch[:, b:c].mean(axis=1))
                    )
                    bar_scores.append((float(t), float(change)))
        for t, change in bar_scores:
            if change > 0.52 and all(abs(s - t) > 2 for s in sections):
                sections.append(t)
    windows = music_windows(y, dur)
    for w in windows:
        a, b = int(w["start"] * ANALYSIS_RATE / HOP), int(w["end"] * ANALYSIS_RATE / HOP) + 1
        w.update(key_estimate(pitch[:, a:b].mean(axis=1)))
    return {
        "duration": dur,
        **levels(path),
        **key_estimate(pitch.mean(axis=1)),
        "bpm": round(float(bpm), 2),
        "tempo_alternatives": rounded([bpm * f for f in (0.25, 0.5, 2, 4) if 15 <= bpm * f <= 300], 2)
        if bpm
        else [],
        "tempo_note": "Sparse or very fast pulse; beat level is ambiguous."
        if sparse_meter
        else "Local beat estimate.",
        "tempo_span": rounded(np.percentile(60 / intervals, [10, 90]), 2) if len(intervals) else [],
        "meter": meter,
        "grid_confidence": grid,
        "beats": rounded(beats, 5),
        "downbeats": rounded(bars, 5),
        "sections": rounded(sorted(sections), 5),
        "accents": accents,
        "profile": profile,
        "windows": windows,
        "loops": loop_options(bars, profile, dur) if grid > 0.45 else [],
    }


def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=60)
    db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS tracks(hash TEXT, version TEXT, data TEXT NOT NULL, PRIMARY KEY(hash,version));
        CREATE TABLE IF NOT EXISTS vectors(hash TEXT, version TEXT, embeddings BLOB NOT NULL, PRIMARY KEY(hash,version));
        CREATE TABLE IF NOT EXISTS paths(root TEXT, path TEXT, size INTEGER, mtime INTEGER, hash TEXT,
          version TEXT, PRIMARY KEY(root,path));
    """)
    return db


def index_library(folder, database):
    root = Path(folder).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Library must be a directory")
    sig = signature()
    report = {"analyzed": 0, "reused": 0, "retired": 0, "errors": []}
    seen = set()
    with closing(connect(database)) as db:
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in FORMATS:
                continue
            key = str(path)
            seen.add(key)
            try:
                st = path.stat()
                row = db.execute(
                    "SELECT size,mtime,version FROM paths WHERE root=? AND path=?", (str(root), key)
                ).fetchone()
                if row == (st.st_size, st.st_mtime_ns, sig):
                    report["reused"] += 1
                    continue
                sha = digest(path)
                exists = db.execute(
                    "SELECT 1 FROM tracks WHERE hash=? AND version=?", (sha, sig)
                ).fetchone()
                if not exists:
                    print(f"Analyzing {path.name}", file=sys.stderr, flush=True)
                    data = analyze(path)
                if path.stat().st_mtime_ns != st.st_mtime_ns or path.stat().st_size != st.st_size:
                    raise ValueError("File changed during analysis")
                with db:
                    if not exists:
                        db.execute(
                            "INSERT OR IGNORE INTO tracks VALUES (?,?,?)",
                            (sha, sig, json.dumps(data, allow_nan=False)),
                        )
                        vectors = np.array([w["embedding"] for w in data["windows"]], dtype="<f4")
                        db.execute(
                            "INSERT OR IGNORE INTO vectors VALUES (?,?,?)", (sha, sig, vectors.tobytes())
                        )
                    db.execute(
                        "INSERT OR REPLACE INTO paths VALUES (?,?,?,?,?,?)",
                        (str(root), key, st.st_size, st.st_mtime_ns, sha, sig),
                    )
                report["reused" if exists else "analyzed"] += 1
            except (OSError, ValueError, RuntimeError) as exc:
                with db:
                    db.execute("DELETE FROM paths WHERE root=? AND path=?", (str(root), key))
                report["errors"].append({"file": key, "error": str(exc)})
        with db:
            for (old,) in db.execute("SELECT path FROM paths WHERE root=?", (str(root),)).fetchall():
                if old not in seen:
                    db.execute("DELETE FROM paths WHERE root=? AND path=?", (str(root), old))
                    report["retired"] += 1
    return report


def load_tracks(folder, database, sheet=None):
    root = str(Path(folder).resolve(strict=True))
    sig = signature()
    excluded = excluded_recordings(sheet or {})
    locked = {r["track_id"] for r in (sheet or {}).get("regions", []) if r.get("track_id")}
    if excluded & locked:
        raise ValueError("A cue locks an excluded recording. Remove the lock or change the exclusions.")
    with closing(connect(database)) as db:
        paths = {
            sha: path
            for sha, path in db.execute(
                "SELECT hash,MIN(path) FROM paths WHERE root=? AND version=? GROUP BY hash", (root, sig)
            )
            if sha not in excluded
        }
        if excluded and not paths:
            raise ValueError("No eligible indexed recordings remain after the exclusions.")
        ids = set(paths)
        if sheet and len(ids) > 12:
            texts = list(dict.fromkeys(r["search"] or "quiet instrumental" for r in sheet["regions"]))
            queries = encode_text(texts)
            ranks = [[] for _ in texts]
            for sha in paths:
                buf = db.execute(
                    "SELECT embeddings FROM vectors WHERE hash=? AND version=?", (sha, sig)
                ).fetchone()[0]
                vectors = np.frombuffer(buf, dtype="<f4").reshape(-1, queries.shape[1])
                for row, value in zip(ranks, (queries @ vectors.T).max(axis=1)):
                    row.append((float(value), sha))
            ids = {sha for row in ranks for _, sha in sorted(row, reverse=True)[:12]}
            ids.update(locked)
        records = []
        for sha in sorted(ids):
            data = db.execute(
                "SELECT data FROM tracks WHERE hash=? AND version=?", (sha, sig)
            ).fetchone()
            if sha not in paths or not data:
                raise ValueError(f"Locked recording is unavailable in this library: {sha}")
            records.append(dict(id=sha, path=paths[sha], **json.loads(data[0])))
        return records
