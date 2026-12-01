"""Watch the locked picture with Gemini, then reconcile its observations with the local clock."""

from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import time
from fractions import Fraction
from pathlib import Path

import numpy as np
from scipy.signal import find_peaks
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal

from media import (
    digest,
    ffmpeg,
    identity,
    make_guide,
    picture_clock,
    read_json,
    read_pcm,
    video_export,
    write_json,
)
from sync_points import NO_OBSERVATION, align_music_outs, musical_action

MODEL = "gemini-3.5-flash-lite"
PROMPT = """Watch this reference movie with its guide audio as a film music editor.
Return broad cue-length scenes spanning the excerpt in order. Seconds are decimal seconds from
the first displayed frame of THIS upload. Observe the action and cuts, pacing, natural sound,
dialogue, energy shifts and dramatic point of view. Separate observed evidence from interpretation.
Give a short musical search phrase describing sound, instrumentation and perceived mood.
Use energy values between 0 and 1. Protect dialogue. Use music=false for deliberate silence.
Use few hits. For each, give an approximate window in seconds, what happens, and whether the
event itself is a cut, an impact, the end of speech, or another visible action. Do not invent
frame precision. Mark alternative emotional readings when uncertain. Include short exposed_sounds
windows for important production effects the score should duck around. Reserve an ending."""


class Hit(BaseModel):
    start: float
    end: float
    kind: Literal["cut", "impact", "speech_end", "action"]
    description: str


class SoundWindow(BaseModel):
    start: float
    end: float


class Scene(BaseModel):
    start: float
    end: float
    observation: str
    purpose: str
    search: str
    alternative: str
    energy_in: float = Field(ge=0, le=1)
    energy_out: float = Field(ge=0, le=1)
    protect_speech: bool
    music: bool
    hits: list[Hit]
    exposed_sounds: list[SoundWindow] = Field(default_factory=list)


class Observation(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    arc: str
    scenes: list[Scene] = Field(min_length=1)


def prepare(picture, job, guide=None, fps=None, tc=None):
    job.mkdir(exist_ok=True, parents=True)
    path = job / "picture.json"
    clock = picture_clock(picture, fps, tc)
    clock["guide_source"] = str(Path(guide).resolve(strict=True)) if guide else None
    clock["guide_sha256"] = digest(guide) if guide else None
    if path.exists() and read_json(path) != clock:
        raise ValueError(
            "This job belongs to a different picture, guide or timeline. Choose a new job folder."
        )
    if not path.exists():
        reserved = ("guide.wav", "spotting.json", "local-evidence.json", "score-plan.json", "gemini")
        if any((job / name).exists() for name in reserved):
            raise ValueError(
                "Existing media or records use the job's filenames. Choose a new job folder."
            )
        write_json(path, clock)
    if not (job / "guide.wav").exists():
        with tempfile.TemporaryDirectory(dir=job) as d:
            temp = Path(d) / "guide.wav"
            make_guide(clock, guide, temp)
            temp.replace(job / "guide.wav")
    return clock


def local_evidence(clock, job):
    cache = job / "local-evidence.json"
    cache_key = identity([clock, "local-evidence-2"])
    if cache.exists() and (record := read_json(cache)).get("key") == cache_key:
        return record
    from scenedetect import AdaptiveDetector, SceneManager, ThresholdDetector, open_video
    from silero_vad import get_speech_timestamps, load_silero_vad
    import torch

    torch.set_num_threads(min(4, os.cpu_count() or 1))
    manager = SceneManager()
    manager.add_detector(AdaptiveDetector(min_scene_len=3))
    manager.add_detector(ThresholdDetector(min_scene_len=3))
    manager.detect_scenes(open_video(clock["picture"]), show_progress=False)
    times = clock["source_frame_pts"]
    rate = float(Fraction(clock["rate"]))
    cuts = []
    for start, _ in manager.get_scene_list():
        n = start.get_frames()
        if n > 0:
            cuts.append(round(times[n] * rate) if times and n < len(times) else n)
    audio = read_pcm(job / "guide.wav", 16000, 1)[:, 0].copy()
    voice = get_speech_timestamps(torch.from_numpy(audio), load_silero_vad(), sampling_rate=16000)
    speech = [[s["start"] / 16000, s["end"] / 16000] for s in voice]
    step = 320
    mono = np.pad(audio, (0, (-len(audio)) % step)).reshape(-1, step)
    rms = np.sqrt(np.mean(mono**2, axis=1))
    db = 20 * np.log10(np.maximum(rms, 1e-6))
    transients = find_peaks(np.diff(db, prepend=db[0]), height=7, distance=5)[0]
    record = {
        "key": cache_key,
        "cuts": sorted(set(cuts)),
        "speech": speech,
        "transients": [round(i * 0.02, 3) for i in transients if db[i] > -38],
        "guide_db_per_100ms": [round(float(np.max(db[i : i + 5])), 1) for i in range(0, len(db), 5)],
    }
    write_json(cache, record)
    return record


def chapters(duration):
    return [
        (max(0, core - 2), min(duration, core + 602), core, min(duration, core + 600))
        for core in range(0, math.ceil(duration), 600)
    ]


def estimate(duration, sample_fps=1):
    return round((1000 + duration * (32 + 268 * sample_fps)) * 0.30 / 1e6 + 2000 * 2.50 / 1e6, 5)


def watch(proxy, brief, model, fps, result_path):
    """One generate request. Save the response before parsing or remote cleanup."""
    from google import genai
    from google.genai import errors, types

    if proxy.stat().st_size >= 2_000_000_000:
        raise ValueError("Proxy exceeds conservative 2 GB upload limit")
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not key:
        raise ValueError("Set GEMINI_API_KEY to enable picture spotting")
    attempt = result_path.with_suffix(".attempt.json")
    result_path.parent.mkdir(parents=True, exist_ok=True)
    if attempt.exists() and not result_path.exists():
        raise ValueError(
            f"A prior generation has an unresolved receipt at {attempt}. Check it before explicitly retrying."
        )
    with genai.Client(
        api_key=key,
        http_options=types.HttpOptions(timeout=180000, retry_options=types.HttpRetryOptions(attempts=1)),
    ) as client:
        file = client.files.upload(file=proxy, config={"mime_type": "video/mp4"})
        try:
            deadline = time.monotonic() + 300
            while file.state and file.state.name == "PROCESSING" and time.monotonic() < deadline:
                time.sleep(2)
                file = client.files.get(name=file.name)
            if not file.state or file.state.name != "ACTIVE":
                raise ValueError(f"Google file was not ready ({file.state})")
            video = types.Part(
                file_data=types.FileData(file_uri=file.uri, mime_type="video/mp4"),
                video_metadata=types.VideoMetadata(fps=fps),
            )
            # Reserve the chapter before the billable request. A timeout or interrupt may
            # happen after Google accepted it. Never silently submit that chapter twice.
            with attempt.open("x", encoding="utf-8") as receipt:
                json.dump({"model": model, "file": file.name, "started_unix": time.time()}, receipt)
            response = client.models.generate_content(
                model=model,
                contents=[
                    types.Content(
                        role="user",
                        parts=[video, types.Part.from_text(text=PROMPT + "\nEditor's brief: " + brief)],
                    )
                ],
                config=types.GenerateContentConfig(
                    media_resolution="MEDIA_RESOLUTION_HIGH",
                    response_mime_type="application/json",
                    response_schema=Observation,
                    max_output_tokens=4000,
                ),
            )
            record = {
                "model": model,
                "model_version": response.model_version,
                "text": response.text,
                "usage": response.usage_metadata.model_dump(mode="json", exclude_none=True)
                if response.usage_metadata
                else {},
            }
            if model == MODEL and record["usage"]:
                usage = record["usage"]
                record["estimated_usage_usd"] = round(
                    (
                        usage.get("prompt_token_count", 0) * 0.30
                        + (usage.get("candidates_token_count", 0) + usage.get("thoughts_token_count", 0))
                        * 2.50
                    )
                    / 1e6,
                    7,
                )
            write_json(result_path, record)
            attempt.unlink(missing_ok=True)
        except errors.ClientError as exc:
            if exc.code in (400, 401, 403, 404, 429):
                attempt.unlink(missing_ok=True)
            raise
        finally:
            try:
                client.files.delete(name=file.name)
            except Exception as exc:
                print(
                    f"Google file cleanup needs attention: {file.name} ({type(exc).__name__})",
                    file=sys.stderr,
                )


def observe(clock, job, brief, model=MODEL, detail=None):
    from google.genai.errors import APIError

    part_list = chapters(clock["duration"])
    fps = 1
    if detail:
        start, end = detail
        if not 0 <= start < end <= clock["duration"] or end - start > 30:
            raise ValueError("Detail range must be within picture and at most 30 seconds")
        part_list, fps = [(start, end, start, end)], 5
    rows = []
    for start, end, core, core_end in part_list:
        key = identity(
            [clock, brief, PROMPT, Observation.model_json_schema(), model, start, end, fps, "proxy-2"]
        )
        raw = job / "gemini" / f"{key}.json"
        if not raw.exists():
            print(
                f"Gemini {model}: {end - start:.1f}s, estimated USD {estimate(end - start, fps):.4f}"
                if model == MODEL
                else f"Gemini {model}: {end - start:.1f}s, custom model pricing",
                file=sys.stderr,
            )
            with tempfile.TemporaryDirectory(dir=job) as d:
                proxy = Path(d) / "reference.mp4"
                video_export(clock, job / "guide.wav", proxy, start=start, duration=end - start)
                try:
                    watch(proxy, brief, model, fps, raw)
                except APIError as exc:
                    if "API_KEY_INVALID" in str(exc):
                        raise ValueError(
                            "Google rejected GEMINI_API_KEY (API_KEY_INVALID). Set a working Gemini Developer API key in this process."
                        ) from None
                    raise ValueError(
                        f"Google rejected or could not complete the spotting request ({exc.code} {exc.status}). Check model access, quota and the chapter receipt."
                    ) from None
        record = read_json(raw)
        parsed = Observation.model_validate_json(record["text"])
        rows.append((start, core, core_end, parsed, str(raw)))
    return rows


def spot(clock, job, observations, local, markers, origin):
    rate = float(Fraction(clock["rate"]))
    count = clock["frames"]
    regions, anchors, exposed = [], [], []
    for offset, core, core_end, report, _ in observations:
        for scene in sorted(report.scenes, key=lambda s: s.start):
            first = max(round(core * rate), round((offset + scene.start) * rate), 0)
            last = min(round(core_end * rate), round((offset + scene.end) * rate), count)
            if first >= last:
                continue
            record = scene.model_dump(exclude={"start", "end", "hits", "exposed_sounds"})
            record.update(first=first, last=last)
            regions.append(record)
            for sound in scene.exposed_sounds:
                a, b = max(first / rate, sound.start + offset), min(last / rate, sound.end + offset)
                if a < b:
                    exposed.append([a, b])
            for hit in scene.hits:
                left = max(0, round((offset + hit.start) * rate))
                right = min(count - 1, round((offset + hit.end) * rate))
                center = (left + right) / 2
                if left > right or not round(core * rate) <= center < min(count, round(core_end * rate)):
                    continue
                candidates = {
                    "cut": local["cuts"],
                    "impact": [round(t * rate) for t in local["transients"]],
                    "speech_end": [round(end * rate) for _, end in local["speech"]],
                    "action": [],
                }[hit.kind]
                matched = [f for f in candidates if left <= f <= right]
                corroborated = hit.kind == "cut" and len(matched) == 1 and right - left <= 2 * rate
                if not first <= center < last and not (
                    corroborated and (left <= first <= right or left <= last <= right)
                ):
                    continue
                anchors.append(
                    {
                        "description": hit.description,
                        "kind": hit.kind,
                        "window": [left, right],
                        "frame": matched[0] if corroborated else (left + right) // 2,
                        "offset_frames": 0,
                        "hard": corroborated,
                        "evidence": matched,
                        "basis": "identified cut in local window"
                        if corroborated
                        else "approximate semantic window",
                    }
                )
    if not regions:
        raise ValueError("Spotting report contains no scenes within this picture")
    # Absorb small timestamp gaps at a midpoint; keep longer unseen regions explicit.
    regions.sort(key=lambda r: r["first"])
    coverage = []
    cursor = 0
    blank = {
        "observation": NO_OBSERVATION,
        "unobserved": True,
        "purpose": "Leave open for review",
        "search": "",
        "alternative": "",
        "energy_in": 0,
        "energy_out": 0,
        "music": False,
        "protect_speech": True,
    }
    for region in regions:
        if region["last"] <= cursor:
            continue
        if region["first"] > cursor + rate:
            coverage.append(dict(blank, first=cursor, last=region["first"]))
        elif coverage and region["first"] > cursor:
            coverage[-1]["last"] = (cursor + region["first"]) // 2
        region["first"] = coverage[-1]["last"] if coverage else 0
        coverage.append(region)
        cursor = region["last"]
    if cursor < count:
        if count - cursor <= rate:
            coverage[-1]["last"] = count
        else:
            coverage.append(dict(blank, first=cursor, last=count))
    for m in markers:
        f, offset = m["frame"], m.get("offset_frames", 0)
        if (
            not isinstance(f, int)
            or not isinstance(offset, int)
            or not 0 <= f < count
            or not 0 <= f + offset < count
        ):
            raise ValueError("Marker and its musical offset must lie inside the picture")
        anchors = [
            a
            for a in anchors
            if a["kind"] == "editor" or not (a["window"][0] - 1 <= f <= a["window"][1] + 1)
        ]
        anchors.append(
            {
                "frame": f,
                "offset_frames": offset,
                "description": m["description"],
                "hard": True,
                "kind": "editor",
                "musical_action": musical_action(m),
                "window": [f, f],
                "basis": "editor mark",
                "evidence": [f],
            }
        )
    align_music_outs(coverage, anchors, rate)
    # Neighboring observations can describe one physical cut from either side.
    # Keep the window that identifies the release when the descriptions differ.
    cut_by_frame = {}
    for a in anchors:
        if a["kind"] == "cut" and a["hard"]:
            if a["frame"] not in cut_by_frame or a["musical_action"] == "music_out":
                cut_by_frame[a["frame"]] = a
    anchors = [
        a for a in anchors if a["kind"] != "cut" or not a["hard"] or cut_by_frame[a["frame"]] is a
    ]
    record = {
        "origin": origin,
        "picture_hash": clock["sha256"],
        "arc": [r.arc for _, _, _, r, _ in observations],
        "receipts": [receipt for *_, receipt in observations],
        "regions": coverage,
        "hits": anchors,
        "speech": local["speech"],
        "exposed_sounds": exposed,
    }
    write_json(job / "spotting.json", record)
    return record


def frame_strip(clock, start, end, out):
    if not 0 <= start < end <= clock["duration"]:
        raise ValueError("Frame strip is outside picture")
    rate = min(float(Fraction(clock["rate"])), 12 / (end - start))
    ffmpeg(
        [
            "-y",
            "-ss",
            start,
            "-i",
            clock["picture"],
            "-map",
            f"0:{clock['video_stream']}",
            "-t",
            end - start,
            "-vf",
            f"fps={rate},scale=240:-2,tile=4x3",
            "-frames:v",
            "1",
            out,
        ]
    )
