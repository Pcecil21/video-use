"""Offline clip warping, sample-precision mixing and delivery checks."""

import json
import math
import re
import tempfile
from collections import defaultdict
from contextlib import ExitStack
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import butter, sosfilt

from common import SAMPLE_RATE, audio, ffmpeg, run, sample, sha256, tool, write_json

BLOCK = SAMPLE_RATE * 4
STEMS = {"full", "vocals", "instrumental", "drums", "bass", "other"}


def finite(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    if not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{label} must be between {low:g} and {high:g}")
    return value


def _map(clip, frames_in, frames_out):
    """Use integer sample boundaries and discard redundant linear anchors."""
    low, high = (0, 0), (frames_in, frames_out)
    anchors = [low]
    for pair in clip.get("anchors", []):
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError("Timing anchors must be pairs of source and target seconds")
        x, y = (sample(finite(value, "Timing anchor", 0, 86400)) for value in pair)
        if (x, y) in (low, high):
            continue
        if not (anchors[-1][0] < x < frames_in and anchors[-1][1] < y < frames_out):
            raise ValueError("Timing anchors must increase on both clocks inside the clip")
        anchors.append((x, y))
    anchors.append(high)
    if all(abs(y - x * frames_out / frames_in) <= 1 for x, y in anchors):
        return []
    return anchors


def _source(plan, clip):
    track_id = clip.get("track")
    if type(track_id) is not int or not 0 <= track_id < len(plan["tracks"]):
        raise ValueError("A clip refers to an unknown track")
    track = plan["tracks"][track_id]
    stem = clip.get("stem", "full")
    if stem not in STEMS:
        raise ValueError(f"Unrecognized stem role {stem}")
    if stem == "full":
        return Path(track["path"]), track["sha256"], track["duration"]
    if stem not in track.get("stems", {}):
        raise ValueError(f"{Path(track['path']).name} does not have its required {stem} stem")
    return (
        Path(track["stems"][stem]),
        track.get("stem_hashes", {}).get(stem),
        track.get("stem_durations", {}).get(stem, track["duration"]),
    )


def _envelope(length, gain_in, gain_out):
    env = np.ones(length, np.float32)
    if gain_in:
        env[:gain_in] *= np.sin(np.linspace(0, np.pi / 2, gain_in, dtype=np.float32))
    if gain_out:
        env[-gain_out:] *= np.cos(np.linspace(0, np.pi / 2, gain_out, dtype=np.float32))
    return env[:, None]


def _clip(plan, clip, index, work, checked):
    path, expected_hash, available = _source(plan, clip)
    if not path.is_file():
        raise ValueError(f"Source file is missing: {path}")
    if path not in checked:
        checked[path] = sha256(path)
    if expected_hash != checked[path]:
        raise ValueError(f"Source changed since planning: {path.name}. Plan again with the current file.")
    first = finite(clip["source_in"], "Source in", 0, available)
    last = finite(clip["source_out"], "Source out", first, available + 0.025)
    duration = finite(clip["duration"], "Clip duration", 0.010, 86400)
    at = finite(clip["at"], "Clip start", 0, plan["duration"])
    frames_in = sample(last - first)
    frames = sample(at + duration) - sample(at)
    if frames_in < sample(0.010) or sample(at) + frames > sample(plan["duration"]) + 1:
        raise ValueError("Clip span or source trim is outside the saved plan")
    finite(frames_in / frames, "Playback speed", 0.4, 2.5)
    shift = finite(clip.get("pitch_semitones", 0), "Pitch shift", -6, 6)
    anchors = _map(clip, frames_in, frames)
    pcm = audio(path, start=first, duration=last - first)
    if len(pcm) < frames_in:
        missing = frames_in - len(pcm)
        if missing > sample(0.025):
            raise ValueError(f"The decoded range ends {missing / SAMPLE_RATE:.3f}s early: {path.name}")
        pcm = np.pad(pcm, ((0, missing), (0, 0)))
    pcm = pcm[:frames_in]
    warped = bool(shift or frames_in != frames or anchors)
    engine = None
    if warped:
        raw = work / "unwarped.wav"
        stretched = work / "stretched.wav"
        sf.write(raw, pcm, SAMPLE_RATE, subtype="FLOAT")
        stretched.unlink(missing_ok=True)
        # On Windows Rubber Band 4's R2 build honors offline map anchors more
        # closely than its R3 build. Use R3 for unmapped stretch and retune.
        engine = "R2" if anchors else "R3"
        command = [tool("rubberband"), "-q", "-2" if anchors else "-3",
                   "-D", f"{frames / SAMPLE_RATE:.10f}"]
        if shift:
            command += ["-p", str(shift)]
            if clip.get("stem") in {"vocals", "full"}:
                command += ["-F"]
        if anchors:
            mapping = work / "timemap.txt"
            mapping.write_text("".join(f"{x} {y}\n" for x, y in anchors), encoding="ascii")
            command += ["--timemap", mapping]
        run([*command, raw, stretched])
        pcm, rate = sf.read(stretched, dtype="float32", always_2d=True)
        if rate != SAMPLE_RATE or pcm.shape[1] != 2 or abs(len(pcm) - frames) > sample(0.05):
            raise ValueError(f"Rubber Band returned an unexpected audio length for {path.name}")
    pcm = np.array(pcm[:frames], dtype=np.float32, copy=True)
    if len(pcm) < frames:
        pcm = np.pad(pcm, ((0, frames - len(pcm)), (0, 0)))
    fade_in, fade_out, bass_in, bass_out = (
        min(frames, sample(finite(clip.get(name, 0), name, 0, duration + 0.025)))
        for name in ("fade_in", "fade_out", "bass_in", "bass_out")
    )
    if bass_in or bass_out:
        bass = sosfilt(butter(2, 145, fs=SAMPLE_RATE, output="sos"), pcm, axis=0)
        pcm -= bass * (1 - _envelope(frames, bass_in, bass_out))
    # A tiny ramp avoids discontinuities when an edit is intentionally instantaneous.
    pcm *= _envelope(frames, max(fade_in, 144), max(fade_out, 144))
    pcm *= 10 ** (finite(clip.get("gain_db", 0), "Clip gain", -50, 14) / 20)
    if not np.isfinite(pcm).all():
        raise ValueError(f"Non-finite samples in {path.name}")
    dest = work / f"clip-{index:03}.wav"
    sf.write(dest, pcm, SAMPLE_RATE, subtype="FLOAT")
    role = clip.get("stem", "full")
    group = role if role != "full" else "vocals" if plan["mode"] == "beat" else "source"
    return (dest, sample(at), group), {
        "clip": index + 1, "source": path.name, "role": role, "at": at,
        "source_samples": frames_in, "samples": frames,
        "pitch_semitones": shift, "warped": warped, "warp_engine": engine,
        "interior_timing_anchors": max(0, len(anchors) - 2),
    }


def _scan(path):
    log = ffmpeg(["-xerror", "-i", path, "-map", "0:a:0", "-af",
                  "loudnorm=I=-12:TP=-1:LRA=11:print_format=json", "-f", "null", "-"])
    matches = re.findall(r'\{\s*"input_i".*?\}', log.stderr.decode(errors="replace"), re.S)
    if not matches:
        raise ValueError(f"Could not measure {Path(path).name}")
    values = json.loads(matches[-1])
    return {key: (round(float(values[item]), 2) if math.isfinite(float(values[item])) else None)
            for key, item in [("integrated_lufs", "input_i"), ("true_peak_dbtp", "input_tp"),
                              ("loudness_range_lu", "input_lra")]}


def _sum(contributions, files, first, length):
    """Sum aligned stream spans using only a few seconds of samples in memory."""
    with ExitStack() as stack:
        readers = [(stack.enter_context(sf.SoundFile(path)), at, group)
                   for path, at, group in contributions]
        for reader, _, _ in readers:
            if reader.samplerate != SAMPLE_RATE or reader.channels != 2:
                raise ValueError(f"Expected stereo PCM at 48 kHz in {reader.name}")
        out = {group: stack.enter_context(sf.SoundFile(path, "w", SAMPLE_RATE, 2, subtype="FLOAT"))
               for group, path in files.items()}
        for start in range(first, first + length, BLOCK):
            size = min(BLOCK, first + length - start)
            full = np.zeros((size, 2), dtype=np.float32)
            partial = {name: np.zeros_like(full) for name in files if name != "master"}
            for reader, at, group in readers:
                left, right = max(start, at), min(start + size, at + len(reader))
                if right <= left:
                    continue
                reader.seek(left - at)
                chunk = reader.read(right - left, dtype="float32", always_2d=True)
                full[left - start : right - start] += chunk
                if group in partial:
                    partial[group][left - start : right - start] += chunk
            out["master"].write(full)
            for name, block in partial.items():
                out[name].write(block)


def _pcm(src, dst, gain, expected):
    with sf.SoundFile(src) as source, sf.SoundFile(dst, "w", SAMPLE_RATE, 2, subtype="PCM_24") as out:
        if len(source) != expected:
            raise ValueError(f"Unexpected duration in {src.name}")
        factor = 10 ** (gain / 20)
        for block in source.blocks(blocksize=BLOCK, dtype="float32", always_2d=True):
            out.write(block * factor)


def _publish_mix(work, out, contributions, first, length, target, peak, stems, name="mix"):
    groups = {group for _, _, group in contributions} if stems else set()
    intermediate = {role: work / f"sum-{role}.wav" for role in ["master", *sorted(groups)]}
    _sum(contributions, intermediate, first, length)
    before = _scan(intermediate["master"])
    if before["true_peak_dbtp"] is None or before["integrated_lufs"] is None:
        raise ValueError("The mix did not produce measurable audio in the requested span")
    gain = min(target - before["integrated_lufs"], peak - 0.1 - before["true_peak_dbtp"], 12.0)
    master = out / f"{name}.wav"
    _pcm(intermediate["master"], master, gain, length)
    output_level = _scan(master)
    if output_level["true_peak_dbtp"] is None or output_level["true_peak_dbtp"] > peak + 0.05:
        raise ValueError("The encoded mix did not meet its peak ceiling")
    if groups:
        stems_dir = out / ("loop-stems" if name == "loop" else "stems")
        stems_dir.mkdir()
        for role in sorted(groups):
            _pcm(intermediate[role], stems_dir / f"{role}.wav", gain, length)
    report = dict(file=master.name, samples=length, sample_rate=SAMPLE_RATE, channels=2, bit_depth=24,
                  requested_lufs=target, gain_db=round(gain, 2), measured=output_level)
    return report


def render(plan, destination, preview=None):
    if plan.get("version") != 1 or plan.get("status") == "blocked":
        raise ValueError("A valid, renderable version 1 plan is required")
    if plan["mode"] not in {"beat", "club", "open-format", "remix", "mashup"}:
        raise ValueError("Unknown mode in mix plan")
    duration = finite(plan["duration"], "Mix duration", 0.10, 7200)
    target = finite(plan.get("target_lufs", -12), "Target loudness", -28, -6)
    peak = finite(plan.get("ceiling_dbtp", -1), "True-peak ceiling", -6, -0.2)
    if destination.exists():
        raise ValueError(f"Choose a new output directory. This one exists: {destination}")
    expected = sample(duration)
    first, length = 0, expected
    if preview is not None:
        first = sample(finite(preview[0], "Preview start", 0, duration))
        length = min(expected - first, sample(finite(preview[1], "Preview duration", 0.1, 120)))
        if length < sample(0.1):
            raise ValueError("The preview starts after the available mix")
    destination.parent.mkdir(parents=True, exist_ok=True)
    tracks = []
    clip_reports = []
    checked = {}
    warnings = list(plan.get("warnings", []))
    with tempfile.TemporaryDirectory(prefix=".dj-render-", dir=destination.parent) as temp:
        work = Path(temp)
        output = work / "output"
        output.mkdir()
        for i, clip in enumerate(plan["clips"]):
            contribution, report = _clip(plan, clip, i, work, checked)
            tracks.append(contribution)
            clip_reports.append(report)
        bed = plan.get("beat")
        if bed:
            from beats import render_beds

            beds = work / "beds"
            beds.mkdir()
            files = render_beds(bed, beds, tool("csound"))
            if plan["mode"] == "remix":
                files = {"drums": files["drums"]}
            for role, path in files.items():
                tracks.append((Path(path), 0, role))
        if not tracks:
            raise ValueError("No playable tracks or arrangement in the saved plan")
        name = "audition" if preview is not None else "mix"
        render_stems = preview is None and (bed is not None or plan["mode"] in {"remix", "mashup"})
        master = _publish_mix(work, output, tracks, first, length, target, peak, render_stems, name)
        if master["measured"]["integrated_lufs"] < target - 1:
            warnings.append("True-peak headroom took precedence over the requested loudness. Dynamics were retained.")
        roll = None
        if plan["mode"] == "beat" and preview is None:
            loop_dir = work / "loop"
            loop_dir.mkdir()
            loop_paths = render_beds(bed, loop_dir, tool("csound"), loop=True)
            loop_length = sample(bed["loop_bars"] * bed["meter"] * 60 / bed["bpm"])
            loop = [(Path(path), 0, role) for role, path in loop_paths.items()]
            roll = _publish_mix(work, output, loop, 0, loop_length, target, peak, True, "loop")
            if roll["measured"]["integrated_lufs"] < target - 1:
                warnings.append("The loop kept its true-peak headroom and is quieter than requested.")
        receipt = dict(status="rendered", mode=plan["mode"], start_seconds=first / SAMPLE_RATE,
                       master=master, loop=roll, clips=clip_reports, warnings=warnings,
                       listening_review="Pending")
        write_json(output / "render-report.json", receipt)
        output.rename(destination)
    return receipt
