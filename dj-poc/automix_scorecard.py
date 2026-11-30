"""Scorecard for automix renders: the measurable half of quality control.

Every check here exists because the defect it catches was found by ear on 2026-11-29 after a render had passed
decode, loudness and stem-sum checks:

  beat_outliers / grid_drift   the beat tracker's grid had extra and missing beats on a sparse intro
  odd_bar_runs                 a song with 14-beat turnarounds left the vocal half a bar out of phase
  grid_lock                    a vocal landed up to 270 ms off the pulse
  key_share                    backing harmony outside the chosen key
  phrase_overlaps              one vocal line running into the next line's pickup
  drop_contrast_db             a "drop" that measured no louder than the verse before it

The scorecard cannot judge taste. A render that passes is safe to send for listening, nothing more.
"""
import json
import subprocess
import warnings
from pathlib import Path

import numpy as np

warnings.filterwarnings("ignore")
import librosa  # noqa: E402
import soundfile as sf  # noqa: E402

AN_SR = 22050      # analysis sample rate


def _mono(x):
    return x if x.ndim == 1 else x.mean(1)


def _onset_env(x, sr, hop=64):
    y = librosa.resample(_mono(x).astype(np.float64), orig_sr=sr, target_sr=AN_SR) if sr != AN_SR else _mono(x)
    env = librosa.onset.onset_strength(y=y, sr=AN_SR, hop_length=hop, center=True)
    return env, np.arange(len(env)) * hop / AN_SR


# ------------------------------------------------------------------ timing
def grid_lock(x, sr, beat_s, start_s, end_s, offset_s=0.0, search_s=0.12):
    """How far the audio's onsets sit from a beat grid inside [start_s, end_s].

    Returns best_shift_ms (positive = the audio is late), the mean onset strength on the beats, and the same
    half a beat away. A grid that scores no better on the beat than off it has nothing clear to measure.
    """
    a, b = int(start_s * sr), int(end_s * sr)
    env, t = _onset_env(x[a:b], sr)
    t = t + start_s

    def score(shift):
        first = offset_s + beat_s * np.ceil((start_s - offset_s - shift) / beat_s) + shift
        g = np.arange(first, end_s, beat_s)
        return float(np.interp(g, t, env).mean()) if len(g) else 0.0

    shifts = np.arange(-search_s, search_s + 1e-9, 0.002)
    scores = [score(s) for s in shifts]
    best = float(shifts[int(np.argmax(scores))])
    return {"best_shift_ms": round(best * 1000, 1), "on_beat": round(score(0.0), 3), "off_beat": round(score(beat_s / 2), 3),
            "best": round(max(scores), 3)}


def grid_drift(x, sr, beat_s, offset_s, start_s, end_s, window_s=30.0):
    """Check that ONE constant grid holds across a source: best local shift per window, in ms.

    A sequenced track stays near 0 everywhere. A drifting or mis-tracked grid shows growing shifts.
    """
    out = []
    t = start_s
    while t + window_s <= end_s + 1e-6:
        r = grid_lock(x, sr, beat_s, t, t + window_s, offset_s)
        out.append({"start_s": round(t, 1), **r})
        t += window_s
    return out


def beat_outliers(beats, tolerance=0.08):
    """Beat intervals more than `tolerance` away from the median interval: extra, missing or wandering beats."""
    beats = np.asarray(beats, dtype=float)
    iv = np.diff(beats)
    med = float(np.median(iv))
    return [{"at_s": round(float(beats[i]), 2), "interval_s": round(float(iv[i]), 3)}
            for i in range(len(iv)) if abs(iv[i] / med - 1) > tolerance]


def odd_bar_runs(beats, downbeats, beats_per_bar=4):
    """Stretches where the tracker's bars are not `beats_per_bar` long and the stretch does not add up to whole
    bars. Each one shifts every later phrase against the bar line unless the arrangement accounts for it."""
    beats = np.asarray(beats, dtype=float)
    idx = [int(np.argmin(np.abs(beats - d))) for d in downbeats]
    gaps = np.diff(idx)
    runs, i = [], 0
    while i < len(gaps):
        if gaps[i] != beats_per_bar:
            j = i
            while j < len(gaps) and gaps[j] != beats_per_bar:
                j += 1
            total = int(idx[j] - idx[i])
            if total % beats_per_bar:
                runs.append({"start_s": round(float(beats[idx[i]]), 3), "end_s": round(float(beats[idx[j]]), 3), "beats": total})
            i = j
        else:
            i += 1
    return runs


# ------------------------------------------------------------------ harmony
def key_share(x, sr, scale_pcs, tuning=None):
    """Share of harmonic energy that falls on the pitch classes of the chosen scale (0-1).

    Wide, detuned pads smear energy onto neighbouring semitones, so real music rarely reads above 0.9; a
    backing track in the wrong key reads near the 7/12 a random signal would give, or below.
    """
    y = librosa.resample(_mono(x).astype(np.float64), orig_sr=sr, target_sr=AN_SR) if sr != AN_SR else _mono(x)
    if tuning is None:
        tuning = librosa.estimate_tuning(y=y, sr=AN_SR)
    c = librosa.feature.chroma_cqt(y=y, sr=AN_SR, hop_length=512, tuning=tuning, norm=None) ** 2
    c = c.mean(1)
    return float(c[list(scale_pcs)].sum() / c.sum())


def tuning_cents(x, sr):
    """Tuning offset from A440 in cents. Reliable on full mixes with instruments; noisy on a lone vocal."""
    y = librosa.resample(_mono(x).astype(np.float64), orig_sr=sr, target_sr=AN_SR) if sr != AN_SR else _mono(x)
    return round(float(librosa.estimate_tuning(y=librosa.effects.harmonic(y), sr=AN_SR)) * 100, 1)


# ------------------------------------------------------------------ arrangement
def phrase_overlaps(placed, tolerance_s=0.5):
    """Vocal phrases whose audio overlaps the next phrase by more than the tolerance (fades and tails overlap
    a little on purpose)."""
    p = sorted(placed, key=lambda q: q["start_s"])
    out = []
    for a, b in zip(p[:-1], p[1:]):
        ov = a["end_s"] - b["start_s"]
        if ov > tolerance_s:
            out.append({"bars": [a["bar"], b["bar"]], "overlap_s": round(ov, 1)})
    return out


def _rms_db(x):
    return 10 * np.log10(np.mean(np.square(x)) + 1e-12)


def section_levels(x, sr, sections):
    return {s["name"]: round(float(_rms_db(x[int(s["start_s"] * sr): int(s["end_s"] * sr)])), 1) for s in sections}


def drop_contrast_db(x, sr, sections):
    """Level of all drop sections minus level of all verse sections, in dB."""
    def pooled(kind):
        parts = [_mono(x)[int(s["start_s"] * sr): int(s["end_s"] * sr)] for s in sections if s["kind"] == kind]
        return _rms_db(np.concatenate(parts)) if parts else None
    d, v = pooled("drop"), pooled("verse")
    return None if d is None or v is None else float(d - v)


# ------------------------------------------------------------------ files
def loudness(path):
    """Integrated loudness (LUFS), loudness range (LU) and true peak (dBFS) from ffmpeg's EBU R128 meter."""
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", "ebur128=peak=true", "-f", "null", "NUL"],
                       capture_output=True, text=True, check=True).stderr
    tail = r[r.rfind("Summary:"):]
    val = lambda key: float(tail.split(key)[1].split()[0])
    return {"lufs": val("I:"), "lra": val("LRA:"), "true_peak": val("Peak:")}


def decodes(path):
    return subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "null", "NUL"], capture_output=True).returncode == 0


# ------------------------------------------------------------------ verdict
_OPS = {"<=": lambda v, lim: v <= lim, ">=": lambda v, lim: v >= lim, "==": lambda v, lim: v == lim}


def check(name, value, op, limit, gate=True, detail=None):
    """One line of the scorecard. gate=False makes it a warning: reported, but it cannot fail the render."""
    ok = value is not None and _OPS[op](value, limit)
    return {"name": name, "value": value, "op": op, "limit": limit, "pass": bool(ok), "gate": gate, "detail": detail}


def verdict(checks):
    failed = [c["name"] for c in checks if c["gate"] and not c["pass"]]
    warn = [c["name"] for c in checks if not c["gate"] and not c["pass"]]
    return {"passed": not failed, "failed": failed, "warnings": warn, "checks": checks}


DEFAULT_GATES = {
    "true_peak_max": -1.0, "lufs_tolerance": 0.6, "lane_residual_max_db": -10.0, "phrase_overlap_s": 0.5,
    "grid_shift_ms": 25.0, "grid_kinds": ["drop"], "key_share_min": 0.55, "drop_contrast_min_db": 3.0,
    "voice_vs_backing_db": [-8.0, 12.0],
}


def score_run(run_dir):
    """Build the scorecard for one finished render folder (spec.json, render_info.json, mix.wav, lane-*.wav)."""
    run_dir = Path(run_dir)
    spec = json.loads((run_dir / "spec.json").read_text())
    info = json.loads((run_dir / "render_info.json").read_text())
    g = {**DEFAULT_GATES, **spec.get("gates", {})}
    mix_path = run_dir / "mix.wav"
    checks = [check("file decodes", decodes(mix_path), "==", True)]
    mix, sr = sf.read(mix_path)
    lanes = {p.stem.replace("lane-", ""): sf.read(p)[0] for p in sorted(run_dir.glob("lane-*.wav"))}
    loud = loudness(mix_path)
    checks.append(check("true peak (dBFS)", loud["true_peak"], "<=", g["true_peak_max"]))
    checks.append(check("loudness off target (LU)", round(abs(loud["lufs"] - spec["target_lufs"]), 2), "<=", g["lufs_tolerance"],
                        detail=f"{loud['lufs']} LUFS, range {loud['lra']} LU"))
    n = min(len(mix), *(len(v) for v in lanes.values()))
    resid = mix[:n] - sum(v[:n] for v in lanes.values())
    checks.append(check("lanes vs master residual (dB)", round(float(_rms_db(resid) - _rms_db(mix[:n])), 1), "<=", g["lane_residual_max_db"]))
    ov = phrase_overlaps(info["placed"], g["phrase_overlap_s"])
    checks.append(check("overlapping vocal phrases", len(ov), "==", 0, detail=ov or None))

    sections = info["sections"]
    backing = sum(v[:n] for k, v in lanes.items() if k != "vocals")
    scale = spec.get("scale_pcs")
    for s in sections:
        lock = grid_lock(backing, sr, info["beat_s"], s["start_s"], s["end_s"])
        clear = lock["on_beat"] > 1.15 * lock["off_beat"]          # only sections with a clear pulse can gate
        gate = s["kind"] in g["grid_kinds"] and clear
        checks.append(check(f"beat offset in {s['name']} (ms)", abs(lock["best_shift_ms"]), "<=", g["grid_shift_ms"], gate=gate,
                            detail=f"on-beat {lock['on_beat']}, off-beat {lock['off_beat']}"))
        if scale:
            share = key_share(backing[int(s["start_s"] * sr): int(s["end_s"] * sr)], sr, scale)
            checks.append(check(f"harmony in key in {s['name']}", round(share, 2), ">=", g["key_share_min"], gate=s["kind"] != "intro"))
    contrast = drop_contrast_db(mix, sr, sections)
    if contrast is not None:
        checks.append(check("drop louder than verse (dB)", round(contrast, 1), ">=", g["drop_contrast_min_db"]))
    # Balance is judged where the singing actually is. (It used to be measured over the drops, which is wrong
    # for a mix whose drops are instrumental.)
    sung = [p for p in info["placed"] if p.get("kind", "vocal") == "vocal"]
    if sung:
        seg = lambda x: np.concatenate([_mono(x)[int(p["start_s"] * sr): min(int(p["end_s"] * sr), n)] for p in sung])
        bal = round(float(_rms_db(seg(lanes["vocals"][:n])) - _rms_db(seg(backing))), 1)
        lo, hi = g.get("vocal_vs_rest_drop_db", g["voice_vs_backing_db"])       # the old key is still honoured
        checks.append(check("sung voice vs backing (dB)", bal, ">=", lo))
        checks.append(check("sung voice not over backing (dB)", bal, "<=", hi))
    for name, pf in (info.get("preflight") or {}).items():
        if "max_drift_ms" in pf:
            checks.append(check(f"source grid drift: {name} (ms)", pf["max_drift_ms"], "<=", 40.0, gate=False))
    card = verdict(checks)
    card.update({"loudness": loud, "section_levels_db": section_levels(mix, sr, sections)})
    (run_dir / "scorecard.json").write_text(json.dumps(card, indent=1))
    return card


def format_card(card):
    lines = []
    for c in card["checks"]:
        mark = "ok  " if c["pass"] else ("FAIL" if c["gate"] else "warn")
        lines.append(f"  {mark} {c['name']}: {c['value']} (needs {c['op']} {c['limit']})" + (f"  [{c['detail']}]" if c["detail"] else ""))
    lines.append("PASSED" if card["passed"] else "FAILED: " + ", ".join(card["failed"]))
    return "\n".join(lines)
