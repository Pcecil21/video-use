"""Shared media clock, decoding and artifact I/O for the scoring skill."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path

import numpy as np

SR = 48000


def command(args, binary=False):
    result = subprocess.run(list(map(str, args)), capture_output=True)
    if result.returncode:
        raise ValueError(
            f"{Path(args[0]).name} failed: {result.stderr.decode('utf-8', 'replace')[-1800:]}"
        )
    return result.stdout if binary else result.stdout.decode("utf-8", "replace")


def ffmpeg(args, binary=False):
    return command(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", *args], binary)


def probe(path, *args):
    return json.loads(command(["ffprobe", "-v", "error", *args, "-of", "json", path]))


def digest(path):
    with Path(path).open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def excluded_recordings(record):
    values = record.get("exclude_track_ids", [])
    if not isinstance(values, list) or not all(
        isinstance(v, str) and re.fullmatch(r"[a-fA-F0-9]{64}", v) for v in values
    ):
        raise ValueError("exclude_track_ids must be a list of SHA-256 recording hashes.")
    return {v.lower() for v in values}


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path, record):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        handle.write(data + "\n")
    try:
        os.replace(handle.name, path)
    finally:
        Path(handle.name).unlink(missing_ok=True)


def identity(record):
    return hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()


def read_pcm(path, sr, channels, start=None, duration=None):
    args = [] if start is None else ["-ss", f"{start:.9f}"]
    args += ["-i", path, "-map", "0:a:0", "-vn"]
    if duration is not None:
        args += ["-t", f"{duration:.9f}"]
    raw = ffmpeg([*args, "-ar", sr, "-ac", channels, "-f", "f32le", "pipe:1"], True)
    return np.frombuffer(raw, dtype="<f4").reshape(-1, channels)


def levels(path):
    args = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-nostats",
        "-i",
        str(path),
        "-map",
        "0:a:0",
        "-vn",
        "-af",
        "ebur128=peak=true:framelog=verbose",
        "-f",
        "null",
        "-",
    ]
    result = subprocess.run(args, capture_output=True)
    log = result.stderr.decode("utf-8", "replace")
    if result.returncode:
        raise ValueError(log[-800:])
    summary = log.rsplit("Summary:", 1)[-1]
    loudness = re.search(r"I:\s*([-\d.]+) LUFS", summary)
    peak = re.search(r"Peak:\s*(-inf|[-\d.]+) dBFS", summary)
    if not loudness or not peak:
        raise ValueError("FFmpeg did not return an EBU R128 summary")
    return {"lufs": float(loudness[1]), "true_peak_dbtp": float(peak[1]) if peak[1] != "-inf" else None}


def tc_frames(tc, rate):
    match = re.fullmatch(r"(\d{2}):(\d{2}):(\d{2})([:;])(\d{2})", tc)
    if not match:
        raise ValueError(f"Invalid SMPTE timecode: {tc}")
    h, m, s, f = map(int, (match[1], match[2], match[3], match[5]))
    nominal = round(rate)
    if h >= 24 or m >= 60 or s >= 60 or f >= nominal:
        raise ValueError(f"Out-of-range timecode: {tc}")
    frames = ((h * 60 + m) * 60 + s) * nominal + f
    if match[4] == ";":
        drop = drop_count(rate)
        if m % 10 and s == 0 and f < drop:
            raise ValueError(f"Skipped drop-frame label: {tc}")
        minutes = h * 60 + m
        frames -= drop * (minutes - minutes // 10)
    return frames


def drop_count(rate):
    if Fraction(rate) not in (Fraction(30000, 1001), Fraction(60000, 1001)):
        raise ValueError("Drop-frame labeling requires 30000/1001 or 60000/1001")
    return round(rate) // 15


def timecode(frame, clock):
    rate = Fraction(clock["rate"])
    n = clock["start_frame"] + int(frame)
    nominal = round(rate)
    sep = ":"
    if clock["drop_frame"]:
        drop = drop_count(rate)
        minute = nominal * 60 - drop
        tens, rest = divmod(n, minute * 10 + drop)
        n += drop * (9 * tens + max(0, (rest - drop) // minute))
        sep = ";"
    sec, f = divmod(n, nominal)
    return f"{sec // 3600 % 24:02}:{sec // 60 % 60:02}:{sec % 60:02}{sep}{f:02}"


def frame_sample(frame, clock):
    return round(Fraction(int(frame) * SR, 1) / Fraction(clock["rate"]))


def picture_clock(path, rate_override=None, start_override=None):
    path = Path(path).resolve(strict=True)
    streams = probe(path, "-show_streams", "-show_format")
    video = next(
        (
            s
            for s in streams["streams"]
            if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    if not video:
        raise ValueError("The reference has no picture stream")
    frames = probe(
        path,
        "-select_streams",
        str(video["index"]),
        "-show_frames",
        "-show_entries",
        "frame=best_effort_timestamp_time,duration_time,pkt_duration_time",
    )["frames"]
    pts = [float(f["best_effort_timestamp_time"]) for f in frames]
    if not pts or any(b <= a for a, b in zip(pts, pts[1:])):
        raise ValueError(
            "Reference has no usable monotonic picture clock. Export a locked CFR reference."
        )
    origin = pts[0]
    nominal = Fraction(video["r_frame_rate"])
    if nominal <= 0:
        raise ValueError("Unable to read a positive picture frame rate")
    # Container clocks sometimes alternate 33/34ms for a true 29.97fps stream.
    vfr = len(pts) > 1 and max(
        abs(t - origin - i / float(nominal)) for i, t in enumerate(pts)
    ) > 0.6 / float(nominal)
    if vfr and not rate_override:
        raise ValueError(
            "Variable-frame-rate picture: give --fps as the Resolve timeline rate or use a locked CFR export."
        )
    rate = Fraction(rate_override) if rate_override else nominal
    if rate <= 0 or rate > 240:
        raise ValueError("Invalid timeline rate")
    dt = float(frames[-1].get("duration_time") or frames[-1].get("pkt_duration_time") or 1 / nominal)
    duration = pts[-1] - origin + dt
    count = len(pts) if not vfr and rate == nominal else round(duration * rate)
    if count < 1:
        raise ValueError("Empty timeline")
    tc = (
        start_override
        or video.get("tags", {}).get("timecode")
        or streams["format"].get("tags", {}).get("timecode")
    )
    if not tc:
        tc = next(
            (s["tags"]["timecode"] for s in streams["streams"] if s.get("tags", {}).get("timecode")),
            "00:00:00:00",
        )
    audio = next((s for s in streams["streams"] if s["codec_type"] == "audio"), None)
    return {
        "picture": str(path),
        "sha256": digest(path),
        "rate": str(rate),
        "frames": count,
        "duration": float(count / rate),
        "start_tc": tc,
        "start_frame": tc_frames(tc, rate),
        "drop_frame": ";" in tc,
        "vfr": bool(vfr),
        "source_origin": origin,
        "source_frame_pts": [round(t - origin, 7) for t in pts] if vfr or rate != nominal else None,
        "source_frames": len(pts),
        "video_stream": video["index"],
        "has_audio": audio is not None,
        "audio_offset": float(audio.get("start_time", origin)) - origin if audio else 0,
    }


def make_guide(clock, external, out):
    """Make a picture-origin PCM guide; separate stems are supplied aligned to frame zero."""
    duration = clock["duration"]
    if external or clock["has_audio"]:
        source = external or clock["picture"]
        offset = 0 if external else clock["audio_offset"]
        chain = ["asetpts=PTS-STARTPTS", "aresample=48000"]
        if offset > 0:
            chain.append(f"adelay={round(offset * SR)}S:all=1")
        elif offset < 0:
            chain += [f"atrim=start={-offset:.9f}", "asetpts=PTS-STARTPTS"]
        args = ["-i", source, "-map", "0:a:0", "-af", ",".join([*chain, "apad"])]
    else:
        args = ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    ffmpeg(["-y", *args, "-t", duration, "-ar", SR, "-ac", 2, "-c:a", "pcm_s24le", out])


def video_export(clock, audio_path, out, start=0, duration=None, audio_filter=None, width=960):
    duration = clock["duration"] - start if duration is None else duration
    # Both streams are trimmed on the same elapsed-picture clock, including for VFR references.
    picture = (
        f"[0:{clock['video_stream']}]setpts=PTS-STARTPTS,trim=start={start}:duration={duration},"
        f"setpts=PTS-STARTPTS,scale='min({width},iw)':-2,scale=trunc(iw/2)*2:ih,"
        f"fps={clock['rate']},tpad=stop_mode=clone:stop_duration=0.2[v]"
    )
    filters = [picture, f"[1:a:0]atrim=start={start}:duration={duration},asetpts=PTS-STARTPTS[a]"]
    inputs = ["-i", clock["picture"], "-i", audio_path]
    amap = "[a]"
    if audio_filter:
        inputs += ["-i", audio_filter]
        filters.append(
            "[a][2:a:0]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.891:latency=1[m]"
        )
        amap = "[m]"
    ffmpeg(
        [
            "-y",
            *inputs,
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[v]",
            "-map",
            amap,
            "-t",
            duration,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-movflags",
            "+faststart",
            out,
        ]
    )
