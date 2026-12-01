"""Render an Audio Blend plan with separate vocal and instrumental lanes."""

from __future__ import annotations

import math
import os
import tempfile
from pathlib import Path
from time import perf_counter

import numpy as np
import soundfile as sf

from dj_blend import RATE, command, need_tool, sample, source_stamp
from vocal_handoff import choose_handoff


VOCAL_LATE_LIMIT = sample(1.5)
VOCAL_POSTROLL = VOCAL_LATE_LIMIT + sample(0.15)


def _is_stereo(audio, frames):
    return audio.shape == (frames, 2) and np.isfinite(audio).all()


def _warp(incoming, anchors, expected, rubberband, directory):
    # Follow Audio Blend's R3 policy for linear warps and R2 for explicit maps.
    frames = len(incoming[0])
    linear = max(abs(y - x * expected / frames) for x, y in anchors) <= sample(0.001)
    engine = "R3" if linear else "R2"
    before, after = directory / "incoming.wav", directory / "warped.wav"
    # The Windows CLI can clip even float output. Reserve shared headroom before
    # stretching and restore the level after reading the result.
    channels = np.concatenate(incoming, axis=1)
    peak = float(np.max(np.abs(channels)))
    pre_gain = min(1.0, 0.5 / peak) if peak else 1.0
    sf.write(before, channels * pre_gain, RATE, subtype="FLOAT")
    args = ["-q", "-3" if linear else "-2", "--ignore-clipping", "-D", f"{expected / RATE:.10f}"]
    if not linear:
        timemap = directory / "map.txt"
        timemap.write_text("".join(f"{x} {y}\n" for x, y in anchors), encoding="ascii")
        args += ["--timemap", timemap]
    started = perf_counter()
    command(rubberband, *args, before, after)
    warp_seconds = perf_counter() - started
    info = sf.info(after)
    audio, rate = sf.read(after, dtype="float32", always_2d=True)
    if (rate != RATE or audio.shape[1] != 4 or info.subtype != "FLOAT"
            or abs(len(audio) - expected) > sample(0.02) or not np.isfinite(audio).all()):
        raise ValueError("Rubber Band returned an unexpected format or length for the incoming stems.")
    if np.max(np.abs(audio)) >= 1.0:
        raise ValueError("Rubber Band hit full scale while stretching the incoming stems.")
    audio /= pre_gain
    correction = expected - len(audio)
    if correction > 0:
        audio = np.pad(audio, ((0, correction), (0, 0)))
    audio = audio[:expected]
    return audio[:, :2], audio[:, 2:], engine, warp_seconds, correction


def _level_summary(audio):
    peak = float(np.max(np.abs(audio)))
    rms = math.sqrt(float(np.mean(np.square(audio, dtype=np.float64))))
    if rms == 0:
        return {"peak_dbfs": None, "rms_dbfs": None, "crest_db": None}
    return {"peak_dbfs": round(20 * math.log10(peak), 2),
            "rms_dbfs": round(20 * math.log10(rms), 2),
            "crest_db": round(20 * math.log10(peak / rms), 2)}


def _publish(staged, directory):
    """Publish verified outputs without replacing any existing file."""
    published = []
    try:
        for file in staged:
            dest = directory / file.name
            if os.name == "nt":
                file.rename(dest)  # Windows rename fails if dest exists.
            else:
                os.link(file, dest)
            published.append(dest)
    except OSError:
        for dest in published:
            dest.unlink()
        raise


def _vocal_lane(outgoing, incoming, lead, boundary, total, mode, at):
    adaptive = mode == "adaptive" or at is not None
    outgoing_fade = incoming_fade = sample(0.008)
    switch = boundary
    evidence = {"method": "fixed_phrase_boundary"}
    if adaptive:
        outgoing_fade, incoming_fade = sample(0.08), sample(0.06)
        first = max(lead + min(outgoing_fade, boundary - lead), boundary - sample(0.5))
        last = max(boundary, min(boundary + VOCAL_LATE_LIMIT, len(outgoing) - sample(0.075), total - incoming_fade))
        if at is not None and not first <= at <= last:
            raise ValueError(f"Vocal handoff must be between {first / RATE:.3f} and {last / RATE:.3f} blend seconds.")
        voice_a = np.pad(outgoing, ((0, total - len(outgoing)), (0, 0)))
        voice_b = np.pad(incoming, ((lead, 0), (0, 0)))
        switch, evidence = choose_handoff(voice_a, voice_b, boundary=boundary, first=first, last=last, rate=RATE, at=at)

    outgoing_fade = min(outgoing_fade, switch - lead)
    incoming_fade = min(incoming_fade, total - switch)
    lane = np.concatenate((outgoing[:switch], incoming[switch - lead:]))
    lane[switch - outgoing_fade:switch] *= np.linspace(1, 0, outgoing_fade, dtype=np.float32)[:, None]
    lane[switch:switch + incoming_fade] *= np.linspace(0, 1, incoming_fade, dtype=np.float32)[:, None]
    return lane, {
        **evidence,
        "fixed_boundary_seconds": boundary / RATE,
        "outgoing_fade_starts_seconds": (switch - outgoing_fade) / RATE,
        "switch_seconds": switch / RATE,
        "incoming_fade_ends_seconds": (switch + incoming_fade) / RATE,
        "both_vocals_active": False,
    }


def render_stem_blend(plan: dict, directory: Path, first: tuple[np.ndarray, np.ndarray],
                      second: tuple[np.ndarray, np.ndarray], rubberband: str, *,
                      handoff="fixed", handoff_at=None) -> dict:
    """Use aligned (vocal, instrumental) stereo excerpts on the plan's source clocks."""
    started = perf_counter()
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    names = ("vocal-lane.wav", "instrumental-lane.wav", "blend.wav")
    for name in names:
        if (directory / name).exists():
            raise FileExistsError(f"Output already exists: {directory / name}")

    lead, overlap, tail = (plan[key] for key in ("outgoing_lead_samples", "overlap_samples",
                                                 "incoming_tail_samples"))
    boundary = lead + overlap
    expected = overlap + tail
    source_tail = sample(plan["track2"]["context"] - plan["track2"]["end"])
    b_frames = plan["map"][-1][0] + source_tail
    if (plan["sample_rate"] != RATE or plan["map"][-1][1] != overlap
            or min(lead, overlap, tail, source_tail) < 2
            or not boundary <= len(first[0]) <= boundary + tail
            or not _is_stereo(first[0], len(first[0])) or not _is_stereo(first[1], boundary)
            or not all(_is_stereo(stem, b_frames) for stem in second)):
        raise ValueError("Separated stems do not match the windows in the Audio Blend plan.")

    with tempfile.TemporaryDirectory(prefix=".stem-blend-", dir=directory) as temp:
        tmp = Path(temp)
        anchors = [*plan["map"], [b_frames, expected]]
        vocal_b, instrumental_b, engine, warp_seconds, correction = _warp(
            second, anchors, expected, rubberband, tmp
        )
        vocal_a, instrumental_a = first
        phase = np.linspace(0, np.pi / 2, overlap, dtype=np.float32)[:, None]
        backing = instrumental_a[lead:] * np.cos(phase) + instrumental_b[:overlap] * np.sin(phase)
        instrumental_lane = np.concatenate((instrumental_a[:lead], backing, instrumental_b[overlap:]))
        vocal_lane, vocal_handoff = _vocal_lane(
            vocal_a, vocal_b, lead, boundary, boundary + tail, handoff, handoff_at,
        )
        outer = min(sample(0.012), lead, tail)
        edges = np.linspace(0, 1, outer, dtype=np.float32)[:, None]
        for lane in (vocal_lane, instrumental_lane):
            lane[:outer] *= edges
            lane[-outer:] *= edges[::-1]
        mix = vocal_lane + instrumental_lane
        mix_peak = float(np.max(np.abs(mix)))
        if not np.isfinite(mix).all() or mix_peak <= 1e-6:
            raise ValueError("The stem blend is silent or invalid.")
        peak = max(mix_peak, float(np.max(np.abs(vocal_lane))), float(np.max(np.abs(instrumental_lane))))
        gain = min(1.0, 10 ** (-1.5 / 20) / peak)
        staged = [tmp / name for name in names]
        for file, audio in zip(staged, (vocal_lane, instrumental_lane, mix), strict=True):
            sf.write(file, audio * gain, RATE, subtype="PCM_24")
            info = sf.info(file)
            if (info.frames, info.samplerate, info.channels, info.subtype) != (boundary + tail, RATE, 2, "PCM_24"):
                raise ValueError(f"Unexpected format or length in {file.name}.")
        vocal, support, combined = (sf.read(file, dtype="float64")[0] for file in staged)
        lane_error = float(np.max(np.abs(vocal + support - combined))) * (2 ** 23)
        if lane_error > 2:
            raise ValueError("The exported stem lanes do not sum to the blended WAV within two PCM24 steps.")
        command(need_tool("ffmpeg"), "-v", "error", "-xerror", "-i", staged[-1], "-f", "null", "-")
        for track in (plan["track1"], plan["track2"]):
            if "source_stamp" in track and tuple(track["source_stamp"]) != source_stamp(track["file"]):
                raise ValueError(f"{Path(track['file']).name} changed during the stem render.")
        _publish(staged, directory)

    return {
        "file": str(directory / names[-1]), "engine": engine, "frames": boundary + tail,
        "duration_seconds": (boundary + tail) / RATE, "overlap_start_seconds": lead / RATE,
        "overlap_end_seconds": boundary / RATE, "pitch_shift_semitones": 0,
        "sample_peak_dbfs": round(20 * math.log10(mix_peak * gain), 2), "gain_db": round(20 * math.log10(gain), 2),
        "decode_verified": True, "lane_sum_error_lsb": lane_error,
        "vocal_lane": str(directory / names[0]), "instrumental_lane": str(directory / names[1]),
        "vocal_handoff": vocal_handoff,
        "warp": {
            "layout": "One four-channel pass: incoming vocal stereo, incoming instrumental stereo",
            "seconds": round(warp_seconds, 3), "input_frames": b_frames, "output_frames": expected,
            "frames_padded_if_positive_or_trimmed_if_negative": correction,
            "vocal_before": _level_summary(second[0]), "vocal_after": _level_summary(vocal_b),
            "instrumental_before": _level_summary(second[1]), "instrumental_after": _level_summary(instrumental_b),
        },
        "render_seconds": round(perf_counter() - started, 3),
    }
