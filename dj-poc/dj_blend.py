"""Analyze two recordings and render one pitch-preserving eight-bar blend."""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from statistics import median

import numpy as np
import soundfile as sf

RATE = 48000
PHRASE_BARS = 8
GRID_MINIMUM = 0.64
TEMPO_MINIMUM = 0.60


def command(*args):
    result = subprocess.run([str(arg) for arg in args], stdin=subprocess.DEVNULL, capture_output=True)
    if result.returncode:
        message = (result.stderr or result.stdout).decode("utf-8", errors="replace")
        raise ValueError(f"{Path(args[0]).name}: {message.strip()[-1500:]}")
    return result


def executable(name):
    override = os.environ.get(f"DJ_POC_{name.upper()}")
    return shutil.which(override or name)


def need_tool(name):
    path = executable(name)
    if not path:
        raise ValueError(f"{name} is unavailable. Run INSTALL.ps1 or set DJ_POC_{name.upper()}.")
    return path


def sample(seconds):
    return round(seconds * RATE)


def source_stamp(path):
    stat = Path(path).stat()
    return stat.st_size, stat.st_mtime_ns


def read_excerpt(path, first, length):
    ffmpeg = need_tool("ffmpeg")
    result = command(ffmpeg, "-v", "error", "-xerror", "-ss", f"{first:.9f}", "-i", path,
                     "-t", f"{length / RATE:.9f}", "-map", "0:a:0", "-ar", RATE, "-ac", 2,
                     "-f", "f32le", "pipe:1")
    pcm = np.frombuffer(result.stdout, dtype="<f4").reshape(-1, 2)
    if len(pcm) < length:
        if length - len(pcm) > RATE // 200:
            raise ValueError(f"{path.name}: decoded excerpt ends early. Confirm source cues.")
        pcm = np.pad(pcm, ((0, length - len(pcm)), (0, 0)))
    return pcm[:length].copy()


def phrase_phase(scores):
    """Require two strong, repeated arrangement changes on the same eight-bar phase."""
    phases = []
    for i in range(PHRASE_BARS):
        observations = sorted((p for j, p in enumerate(scores) if j > 0 and j % PHRASE_BARS == i), reverse=True)
        if len(observations) >= 2:
            phases.append(((observations[0] + observations[1]) / 2, observations[1], i))
    if len(phases) < 2:
        raise ValueError("Too few observed bar boundaries to infer an eight-bar phrase phase.")
    phases.sort(reverse=True)
    best, repeated, phase = phases[0]
    margin = best - phases[1][0]
    baseline = median(scores[1:])
    spread = max(0.02, 1.4826 * median(abs(score - baseline) for score in scores[1:]))
    if repeated < max(0.10, baseline + 2.5 * spread) or margin < max(0.025, spread):
        raise ValueError("Arrangement changes do not establish a clear repeating eight-bar phrase start.")
    return phase, round(min(1.0, (repeated - baseline + margin) / (8 * spread)), 3)


def graph(track, bpm_override, manual_phrase, shared_meter, *, outgoing):
    side = 1 if outgoing else 2
    name = Path(track["path"]).name
    hint = f"Confirm the BPM and an actual phrase start with --bpm{side} and --phrase{side}."
    bpm = bpm_override if bpm_override is not None else track.get("bpm")
    pulse = track.get("pulse_diagnostics", {})
    alternative_strength = max(pulse.get("alternative_periodicity", {}).values(), default=0)
    octave_conflict = alternative_strength > pulse.get("periodicity_at_estimated_bpm", 0) + 0.12
    if not bpm or (bpm_override is None and (track["bpm_confidence"] < TEMPO_MINIMUM or octave_conflict)):
        raise ValueError(f"{name}: detected tempo is uncertain or has a half/double-time ambiguity. {hint}")
    if not 30 <= bpm <= 300:
        raise ValueError(f"{name}: usable BPM range is 30–300.")
    meter = shared_meter or track["meter"]
    if meter is None and manual_phrase is not None:
        raise ValueError(f"{name}: meter is uncertain. Supply --meter along with the confirmed phrase start.")
    if manual_phrase is not None:
        if not math.isfinite(manual_phrase) or not 0 <= manual_phrase < track["duration"]:
            raise ValueError(f"{name}: phrase start must be inside the recording.")
        beat_seconds = 60 / bpm
        bar_seconds = beat_seconds * meter
        # Extend in both directions from the user's certified position and keep its modulo-8 phase.
        first_bar = math.ceil(-manual_phrase / bar_seconds - 1e-8)
        last_bar = math.floor((track["duration"] - manual_phrase + 0.001) / bar_seconds)
        downbeats = [max(0, manual_phrase + bar * bar_seconds) for bar in range(first_bar, last_bar + 1)]
        phase = -first_bar % PHRASE_BARS
        evidence = {"basis": "Listener-supplied phrase anchor on a constant tempo grid",
                    "confidence": None, "anchor_seconds": manual_phrase}
    else:
        if track["grid_confidence"] < GRID_MINIMUM or meter is None or len(track["downbeats"]) < 10:
            raise ValueError(f"{name}: downbeats or meter are uncertain. {hint}")
        if bpm_override is not None and track["bpm"] and abs(bpm_override / track["bpm"] - 1) > 0.05:
            raise ValueError(f"{name}: the BPM override changes the downbeat grid. {hint}")
        if shared_meter and shared_meter != track["meter"]:
            raise ValueError(f"{name}: the meter override changes the detected bar grid. {hint}")
        try:
            phase, confidence = phrase_phase(track["bar_novelty"])
        except ValueError as exc:
            raise ValueError(f"{name}: {exc} {hint}") from exc
        downbeats = track["downbeats"]
        evidence = {"basis": "Estimated downbeats and repeated bar-level arrangement changes",
                    "confidence": confidence, "phase_from_first_detected_bar": phase}
    candidates = range(phase, len(downbeats) - PHRASE_BARS, PHRASE_BARS)
    # Require a complete phrase, one bar of audible context and real constituent beats.
    order = reversed(list(candidates)) if outgoing else candidates
    for i in order:
        j = i + PHRASE_BARS
        if (outgoing and i < 1) or (not outgoing and j + 1 >= len(downbeats)):
            continue
        marks = []
        for a, b in zip(downbeats[i:j], downbeats[i + 1 : j + 1]):
            if manual_phrase is not None:
                internal = [a + (b - a) * k / meter for k in range(1, meter)]
            else:
                internal = [t for t in track["beats"] if a + 0.075 < t < b - 0.075]
            if len(internal) != meter - 1 or not 0.80 <= (b - a) / (60 * meter / bpm) <= 1.20:
                break
            marks.extend((a, *internal))
        else:
            start, end = downbeats[i], downbeats[j]
            return {"bpm": bpm, "meter": meter, "start": start, "end": end,
                    "context": downbeats[max(0, i - 2)] if outgoing else downbeats[min(len(downbeats) - 1, j + 2)],
                    "marks": [*marks, end], "evidence": evidence}
    raise ValueError(f"{name}: no complete eight-bar phrase with a consistent beat grid and enough context. {hint}")


def compatibility(a, b):
    """Global major/minor key comparison, with no transposition."""
    notes = "C C# D D# E F F# G G# A A# B".split()
    flats = {"Db": "C#", "Eb": "D#", "Gb": "F#", "Ab": "G#", "Bb": "A#"}
    pitches = []
    for track in (a, b):
        key = track.get("key")
        if not key or track["key_confidence"] < 0.28:
            return "Uncertain key. Listen to the actual overlap."
        tonic, mode = key.split()
        pitches.append((notes.index(flats.get(tonic, tonic)), mode))
    (x, mode_a), (y, mode_b) = pitches
    distance = (y - x) % 12
    if distance == 0 and mode_a == mode_b:
        return "Same estimated key. Check chord changes in the overlap."
    if mode_a != mode_b and distance == (9 if mode_a == "major" else 3):
        return "Relative major/minor. Check chord changes in the overlap."
    if mode_a == mode_b and distance in (5, 7):
        return "Adjacent keys by fifth. Check chord changes in the overlap."
    return "Potential key clash in the blend. The source pitches are preserved."


def make_plan(a, b, args):
    first = graph(a, args.bpm1, args.phrase1, args.meter, outgoing=True)
    second = graph(b, args.bpm2, args.phrase2, args.meter, outgoing=False)
    if first["meter"] != second["meter"]:
        raise ValueError("The two bar grids have different meters. Confirm a shared meter or use another pair.")
    ratio = first["bpm"] / second["bpm"]
    if abs(ratio - 1) > args.max_change / 100:
        alternative = min(abs(ratio * f - 1) for f in (0.5, 2))
        if alternative < 0.08:
            raise ValueError("The detected tempos differ by roughly half/double time. Confirm --bpm1 and --bpm2.")
        raise ValueError(f"Matching the two tempos requires {abs(ratio - 1) * 100:.1f}% speed change. "
                         f"The current limit is {args.max_change:g}%. Choose a closer pair or adjust --max-change.")
    map_a = [sample(t - first["start"]) for t in first["marks"]]
    map_b = [sample(t - second["start"]) for t in second["marks"]]
    per_beat = [(y1 - y0) / (x1 - x0) for x0, x1, y0, y1 in zip(map_b, map_b[1:], map_a, map_a[1:])]
    if any(abs(1 / shift - 1) > (args.max_change / 100 + 0.035) for shift in per_beat):
        raise ValueError("A local beat would need a much larger stretch than the average tempo suggests. "
                         "Check the downbeat and any half/double-time detection before rendering.")
    return {
        "track1": {**first, "file": a["path"]}, "track2": {**second, "file": b["path"]},
        "tempo_ratio_track2": first["bpm"] / second["bpm"],
        "source_overlap_bars": PHRASE_BARS, "sample_rate": RATE, "pitch_shift_semitones": 0,
        "outgoing_lead_samples": sample(first["start"] - first["context"]),
        "overlap_samples": map_a[-1],
        "map": list(map(list, zip(map_b, map_a))),
        "incoming_tail_samples": sample((second["context"] - second["end"]) * median(per_beat[-first["meter"] :])),
    }


def render(plan, dest, rubberband):
    a, b = plan["track1"], plan["track2"]
    lead, overlap, tail = (plan[name] for name in ("outgoing_lead_samples", "overlap_samples", "incoming_tail_samples"))
    a_pcm = read_excerpt(Path(a["file"]), a["context"], lead + overlap)
    source_tail = sample(b["context"] - b["end"])
    b_frames = plan["map"][-1][0] + source_tail
    b_pcm = read_excerpt(Path(b["file"]), b["start"], b_frames)
    expected = overlap + tail
    anchors = [*plan["map"], [b_frames, expected]]
    linear = max(abs(y - x * expected / b_frames) for x, y in anchors) <= sample(0.001)
    engine = "R3" if linear else "R2"
    with tempfile.TemporaryDirectory(prefix=".dj-poc-", dir=dest.parent) as directory:
        tmp = Path(directory)
        raw, warped, rendered = (tmp / name for name in ("source.wav", "warped.wav", "blend.wav"))
        sf.write(raw, b_pcm, RATE, subtype="FLOAT")
        args = ["-q", "-3" if linear else "-2", "-D", f"{expected / RATE:.10f}"]
        if not linear:
            timemap = tmp / "map.txt"
            timemap.write_text("".join(f"{x} {y}\n" for x, y in anchors), encoding="ascii")
            args += ["--timemap", timemap]
        command(rubberband, *args, raw, warped)
        b_pcm, rate = sf.read(warped, dtype="float32", always_2d=True)
        if rate != RATE or b_pcm.shape[1] != 2 or abs(len(b_pcm) - expected) > 0.02 * RATE:
            raise ValueError("Rubber Band returned an unexpected rate or length.")
        b_pcm = b_pcm[:expected]
        if len(b_pcm) < expected:
            b_pcm = np.pad(b_pcm, ((0, expected - len(b_pcm)), (0, 0)))
        phase = np.linspace(0, np.pi / 2, overlap, dtype=np.float32)[:, None]
        middle = a_pcm[lead:] * np.cos(phase) + b_pcm[:overlap] * np.sin(phase)
        mix = np.concatenate((a_pcm[:lead], middle, b_pcm[overlap:]))
        # Short outer ramps keep excerpt edges click-free and leave the phrase anchors in place.
        ramp = np.linspace(0, 1, sample(0.012), dtype=np.float32)[:, None]
        mix[:len(ramp)] *= ramp
        mix[-len(ramp):] *= ramp[::-1]
        peak = float(np.max(np.abs(mix)))
        if not np.isfinite(mix).all() or peak <= 1e-6:
            raise ValueError("The blended excerpt is silent or invalid.")
        gain = min(1.0, 10 ** (-1.5 / 20) / peak)
        sf.write(rendered, mix * gain, RATE, subtype="PCM_24")
        info = sf.info(rendered)
        if (info.frames, info.samplerate, info.channels, info.subtype) != (lead + expected, RATE, 2, "PCM_24"):
            raise ValueError("Rendered WAV did not match the planned duration or format.")
        command(need_tool("ffmpeg"), "-v", "error", "-xerror", "-i", rendered, "-f", "null", "-")
        for track in (a, b):
            if "source_stamp" in track and tuple(track["source_stamp"]) != source_stamp(track["file"]):
                raise ValueError(f"{Path(track['file']).name} changed during the render.")
        rendered.rename(dest)
    return {"file": str(dest), "engine": engine, "frames": lead + expected,
            "duration_seconds": (lead + expected) / RATE,
            "overlap_start_seconds": lead / RATE, "overlap_end_seconds": (lead + overlap) / RATE,
            "sample_peak_dbfs": round(20 * math.log10(peak * gain), 2),
            "gain_db": round(20 * math.log10(gain), 2), "decode_verified": True}


def source_summary(data):
    summary = {k: v for k, v in data.items() if k not in {"beats", "downbeats", "bar_novelty"}}
    summary["detected_beats"] = len(data["beats"])
    summary["detected_downbeats"] = len(data["downbeats"])
    return summary


def save_report(path, data):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as file:
        temp = Path(file.name)
        json.dump(data, file, ensure_ascii=False, allow_nan=False, indent=2)
        file.write("\n")
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description="Render a two-recording, eight-bar DJ blend on Windows.")
    parser.add_argument("first", type=Path, nargs="?")
    parser.add_argument("second", type=Path, nargs="?")
    parser.add_argument("--out", type=Path, default=Path("blend.wav"))
    parser.add_argument("--bpm1", type=float)
    parser.add_argument("--bpm2", type=float)
    parser.add_argument("--phrase1", type=float, help="Known eight-bar phrase start in track 1, in source seconds")
    parser.add_argument("--phrase2", type=float, help="Known eight-bar phrase start in track 2, in source seconds")
    parser.add_argument("--meter", type=int, help="Confirmed shared beats per bar")
    parser.add_argument("--max-change", type=float, default=12,
                        help="Maximum allowed speed change as a percentage (default 12)")
    parser.add_argument("--doctor", action="store_true")
    parser.add_argument("--warm-model", action="store_true")
    args = parser.parse_args()
    if args.warm_model:
        from audio_analysis import warm_model

        warm_model()
        print("Beat This checkpoint is ready.")
        return 0
    rubberband = need_tool("rubberband")
    if args.doctor:
        for name in ("ffmpeg", "ffprobe", "rubberband"):
            candidate = need_tool(name)
            command(candidate, "--version" if name == "rubberband" else "-version")
            print(f"{name} {candidate}")
        import audio_analysis

        print(f"Analysis ready from {audio_analysis.__file__}")
        return 0
    if not args.first or not args.second:
        parser.error("Provide two local audio files.")
    if not 0 <= args.max_change <= 40 or args.meter is not None and not 2 <= args.meter <= 12:
        parser.error("Use --max-change between 0 and 40 and --meter between 2 and 12.")
    first, second = (p.resolve(strict=True) for p in (args.first, args.second))
    if first == second or not (first.is_file() and second.is_file()):
        parser.error("Provide two different audio files.")
    dest = args.out.resolve()
    if dest.suffix.lower() != ".wav" or dest.exists():
        parser.error("Choose a new WAV path with --out.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    report = dest.with_suffix(".report.json")
    from audio_analysis import analyze

    tracks = []
    data = {"status": "analysis", "sources": [str(first), str(second)], "tracks": []}
    try:
        for path in (first, second):
            stamp = source_stamp(path)
            result = analyze(path)
            if stamp != source_stamp(path):
                raise ValueError(f"{path.name} changed during analysis.")
            result["path"] = str(path)
            result["source_stamp"] = stamp
            tracks.append(result)
            data["tracks"].append(source_summary(result))
            print(f"{path.name} | BPM {result['bpm']} (confidence {result['bpm_confidence']:.2f}) | "
                  f"key {result['key'] or 'unknown'} (confidence {result['key_confidence']:.2f}) | "
                  f"downbeat confidence {result['grid_confidence']:.2f}", flush=True)
            if result["bpm_alternatives"]:
                print("Tempo alternatives:", ", ".join(map(str, result["bpm_alternatives"])), flush=True)
            for warning in result.get("warnings", []):
                print(warning, flush=True)
        data["key_compatibility"] = compatibility(*tracks)
        print(data["key_compatibility"], flush=True)
        plan = make_plan(*tracks, args)
        for cue, track in zip((plan["track1"], plan["track2"]), tracks, strict=True):
            cue["source_stamp"] = track["source_stamp"]
        data.update(status="planned", plan=plan)
        save_report(report, data)
        for number, cue in enumerate((plan["track1"], plan["track2"]), 1):
            print(f"Track {number} phrase {cue['start']:.3f}s to {cue['end']:.3f}s · "
                  f"{cue['evidence']['basis']}", flush=True)
        print(f"Track 2 speed {plan['tempo_ratio_track2']:.5f}×. Pitch change 0 semitones.", flush=True)
        result = render(plan, dest, rubberband)
        data.update(status="rendered", render=result)
        save_report(report, data)
        print(f"Rendered {result['duration_seconds']:.3f}s to {dest}", flush=True)
        print(f"Report {report}", flush=True)
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        data.update(status="blocked", reason=str(exc))
        save_report(report, data)
        print(f"Blend stopped. {exc}", flush=True)
        print(f"Report {report}", flush=True)
        return 2


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    try:
        raise SystemExit(main())
    except (ValueError, OSError, RuntimeError) as error:
        raise SystemExit(f"DJ PoC: {error}")
