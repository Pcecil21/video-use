"""Render an editable decision file at sample precision and publish a complete package."""

from __future__ import annotations

import copy
import csv
import json
import math
import tempfile
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import butter, sosfilt

from media import (
    SR,
    digest,
    excluded_recordings,
    ffmpeg,
    frame_sample,
    levels,
    probe,
    read_json,
    read_pcm,
    timecode,
    video_export,
    write_json,
)
from interchange import verify_interchange
from sync_points import bind_music_outs


MUSIC_OUT_FLOOR_DBFS = -72


def validate(plan, clock):
    if (
        plan["format"] != 1
        or plan["picture_hash"] != clock["sha256"]
        or any(
            clock[k] != plan["clock"].get(k)
            for k in ("rate", "frames", "start_tc", "start_frame", "drop_frame")
        )
    ):
        raise ValueError("Plan does not match the locked picture and timecode")
    cursor = 0
    checked = {}
    excluded = excluded_recordings(plan)
    for i, c in enumerate(plan["cues"]):
        if c["first"] != cursor or not isinstance(c["last"], int) or c["last"] <= cursor:
            raise ValueError("Invalid cue sequence or missing timeline samples")
        cursor = c["last"]
        bind_music_outs(c, plan["cues"][i - 1] if i else None)
        if not c["track"]:
            continue
        if c["track"] in excluded or (c.get("original_track") or "").lower() in excluded:
            raise ValueError(f"An excluded recording was placed in cue {i + 1}.")
        path = Path(c["source"]).resolve(strict=True)
        if path not in checked:
            checked[path] = digest(path)
        if checked[path] != c["track"]:
            raise ValueError(f"Source content changed: {path.name}. Reindex and replan.")
        if not 0.97 <= c["speed"] <= 1.03 or not math.isfinite(c["gain_db"]) or abs(c["gain_db"]) > 60:
            raise ValueError("Invalid speed or gain in edit file")
        if not c["pieces"] or any(
            not 0 <= p["in"] < p["out"] <= c["source_duration"] + 0.001 for p in c["pieces"]
        ):
            raise ValueError("A source edit lies outside its recording")
        for binding in c["bindings"]:
            accent = binding.get("source_accent")
            if binding["musical_action"] == "attack" and accent is not None:
                j = binding["piece_index"]
                p = c["pieces"][j]
                if not p["in"] - 1e-6 <= accent <= p["out"] + 1e-6:
                    raise ValueError(
                        "A locked accent was trimmed out of its source piece. Replan the cue."
                    )
                delta = sum(p["out"] - p["in"] for p in c["pieces"][:j]) + accent - p["in"]
                binding["musical_frame"] = round(
                    c["first"] + delta / c["speed"] * float(Fraction(clock["rate"])), 3
                )
                binding["error_frames"] = round(
                    binding["musical_frame"] - binding["frame"] - binding["offset_frames"], 3
                )
        expected = sum(p["out"] - p["in"] for p in c["pieces"]) / c["speed"]
        if (
            abs(expected - (frame_sample(c["last"], clock) - frame_sample(c["first"], clock)) / SR)
            > 0.002
        ):
            raise ValueError("Source pieces no longer fit their cue duration. Replan the revised cue.")
    if cursor != clock["frames"]:
        raise ValueError("Edit does not reach picture end")


def source_audio(cue, tail, dry_dir, cue_id):
    parts = []
    dry = []
    pieces = copy.deepcopy(cue["pieces"])
    pieces[-1]["out"] += tail * cue["speed"]
    for i, p in enumerate(pieces):
        a, b = p["in"], min(p["out"], cue["source_duration"])
        handle = max(0, a - 1)
        stop = min(cue["source_duration"], b + 1)
        audio = read_pcm(cue["source"], SR, 2, start=handle, duration=stop - handle)
        name = f"{cue_id}-{i + 1:02}.wav"
        sf.write(dry_dir / name, audio, SR, subtype="PCM_24")
        dry.append(
            {"file": "dry/" + name, "source_in": handle, "source_out": stop, "edit_in": a, "edit_out": b}
        )
        n = round((a - handle) * SR)
        part = audio[n : n + round((b - a) * SR)].copy()
        if not len(part):
            raise ValueError("The decoder returned an empty source interval")
        if parts:
            overlap = min(round(0.012 * SR), len(parts[-1]), n)
            if overlap:
                phase = np.linspace(0, np.pi / 2, overlap, endpoint=False, dtype=np.float32)[:, None]
                parts[-1][-overlap:] = parts[-1][-overlap:] * np.cos(phase) + audio[
                    n - overlap : n
                ] * np.sin(phase)
        parts.append(part)
    return np.concatenate(parts), dry


def fade(audio, seconds, incoming):
    n = min(len(audio), max(0, round(seconds * SR)))
    if n:
        curve = np.sin(np.linspace(0, np.pi / 2, n, dtype=np.float32))[:, None]
        if incoming:
            audio[:n] *= curve
        else:
            audio[-n:] *= curve[::-1]


def duck(audio, start, intervals):
    # Sample a slow control envelope. Keep the deeper ride where speech intervals overlap.
    positions = np.arange(0, len(audio) + 480, 480)
    db = np.zeros(len(positions))
    seconds = (positions + start) / SR
    for a, b in intervals:
        if b + 0.24 < seconds[0] or a - 0.12 > seconds[-1]:
            continue
        env = np.interp(seconds, [a - 0.12, a, b, b + 0.24], [0, -7, -7, 0])
        db = np.minimum(db, env)
    if np.any(db):
        for pos in range(0, len(audio), SR * 8):
            end = min(len(audio), pos + SR * 8)
            audio[pos:end] *= (10 ** (np.interp(np.arange(pos, end), positions, db) / 20))[:, None]


def measured_attack(audio, sample, rate):
    """Independent spectral-flux localization, for audition triage; can pick a nearby transient."""
    hop, width = 120, 480
    radius = round(0.10 * SR)
    lo = max(0, sample - radius - width)
    hi = min(len(audio), sample + radius + width)
    if hi - lo < 2 * width:
        return None
    mono = audio[lo:hi].mean(axis=1)
    blocks = np.lib.stride_tricks.sliding_window_view(mono, width)[::hop]
    mags = np.abs(np.fft.rfft(blocks * np.hanning(width), axis=1))
    flux = np.maximum(np.diff(np.log1p(mags), axis=0), 0).sum(axis=1)
    if not len(flux) or np.max(flux) < max(0.12, 2 * np.median(flux)):
        return None
    peak = lo + (int(np.argmax(flux)) + 1) * hop + width // 2
    return round((peak - sample) * rate / SR, 3)


def audit_music_outs(cues, path, clock):
    """Check the final PCM on both sides of each required release."""
    checks = []
    with sf.SoundFile(path) as master:
        for i, cue in enumerate(cues):
            for hit in cue["bindings"]:
                if not hit["hard"] or hit["musical_action"] != "music_out":
                    continue
                target = hit["frame"] + hit["offset_frames"]
                sample = frame_sample(target, clock)
                check = {
                    "cue": cue["id"],
                    "picture_frame": hit["frame"],
                    "target_frame": target,
                    "sample": sample,
                    "planned_frame": hit.get("musical_frame"),
                    "verified": False,
                }
                checks.append(check)
                if hit.get("musical_frame") != target:
                    check["review"] = (
                        "Place the end of a scored cue and the start of deliberate silence on the target."
                    )
                    continue
                end = cue["last"]
                for following in cues[i + 1 :]:
                    if (
                        following["track"]
                        or following.get("gap")
                        or not following.get("intentional_silence", True)
                    ):
                        break
                    end = following["last"]
                previous_frame = frame_sample(target - 1, clock)
                master.seek(previous_frame)
                lead = master.read(sample - previous_frame, dtype="float32", always_2d=True)
                peak = float(np.max(np.abs(lead)))
                silent_samples = frame_sample(end, clock) - sample
                nonzero = sum(
                    np.count_nonzero(block)
                    for block in master.blocks(
                        blocksize=SR, frames=silent_samples, dtype="float32", always_2d=True
                    )
                )
                check.update(
                    silence_until_frame=end,
                    silence_samples_checked=silent_samples,
                    nonzero_channel_values=nonzero,
                    preceding_frame_peak_dbfs=round(20 * math.log10(peak), 2) if peak else None,
                    preceding_frame_floor_dbfs=MUSIC_OUT_FLOOR_DBFS,
                )
                if nonzero:
                    check["review"] = "Music remains in the marked silence."
                elif peak < 10 ** (MUSIC_OUT_FLOOR_DBFS / 20):
                    check["review"] = (
                        "The preceding picture frame has too little musical signal to confirm the stop."
                    )
                else:
                    check["verified"] = True
    return checks


def audit_joins(cues, work, clock):
    checks = []
    lowpass = butter(3, 160, fs=SR, output="sos")
    for a, b in zip(cues, cues[1:]):
        if not a["track"] or not b["track"]:
            continue
        check = {"from": a["id"], "to": b["id"], "frame": b["first"], "method": b["transition"]["type"]}
        overlap = frame_sample(a["xml_end"], clock) - frame_sample(b["first"], clock)
        if overlap > SR * 0.025:
            with sf.SoundFile(work / (a["id"] + ".wav")) as previous:
                previous.seek(frame_sample(b["first"], clock) - frame_sample(a["first"], clock))
                x = previous.read(overlap, always_2d=True)
            with sf.SoundFile(work / (b["id"] + ".wav")) as incoming:
                y = incoming.read(overlap, always_2d=True)
            n = min(len(x), len(y))
            x, y = x[:n], y[:n]

            def summation(left, right):
                left_energy = np.mean(left**2)
                right_energy = np.mean(right**2)
                if min(left_energy, right_energy) < 1e-7:
                    return None
                return round(
                    float(
                        10
                        * np.log10(
                            max(1e-12, np.mean((left + right) ** 2)) / (left_energy + right_energy)
                        )
                    ),
                    2,
                )

            check["overlap_seconds"] = round(overlap / SR, 4)
            check["sum_delta_db"] = summation(x, y)
            check["bass_sum_delta_db"] = summation(
                sosfilt(lowpass, x, axis=0), sosfilt(lowpass, y, axis=0)
            )
            values = [v for v in (check["sum_delta_db"], check["bass_sum_delta_db"]) if v is not None]
            if any(v < -4 or v > 2.6 for v in values):
                check["review"] = (
                    "Strong cancellation or reinforcement in the overlap. Audition a shorter release or a cut."
                )
        checks.append(check)
    return checks


def xml_timeline(path, clock, cues, destination):
    def el(parent, name, value=None, **attrs):
        e = ET.SubElement(parent, name, attrs)
        if value is not None:
            e.text = str(value)
        return e

    rate = Fraction(clock["rate"])
    ntsc = rate.denominator == 1001
    if rate != Fraction(round(rate) * 1000, 1001) and rate.denominator != 1:
        return False

    def rate_tag(parent):
        r = el(parent, "rate")
        el(r, "timebase", round(rate))
        el(r, "ntsc", "TRUE" if ntsc else "FALSE")

    def sample_format(parent):
        sample = el(parent, "samplecharacteristics")
        el(sample, "depth", 24)
        el(sample, "samplerate", SR)

    root = ET.Element("xmeml", version="5")
    seq = el(root, "sequence", id="score-sequence")
    el(seq, "name", "Picture score")
    el(seq, "duration", clock["frames"])
    rate_tag(seq)
    tc = el(seq, "timecode")
    rate_tag(tc)
    el(tc, "string", clock["start_tc"])
    el(tc, "frame", clock["start_frame"])
    el(tc, "displayformat", "DF" if clock["drop_frame"] else "NDF")
    media = el(seq, "media")
    audio = el(media, "audio")
    el(audio, "numOutputChannels", 2)
    sample_format(el(audio, "format"))
    for lane in (0, 1):
        for ch in (1, 2):
            track = el(audio, "track")
            for ci, c in enumerate((c for c in cues if c["track"] and c["lane"] == lane), 1):
                clip = el(track, "clipitem", id=c["id"] + "-" + str(ch))
                length = c["xml_end"] - c["first"]
                el(clip, "name", c["id"] + " " + Path(c["source"]).stem)
                el(clip, "duration", length)
                rate_tag(clip)
                for k, v in (("start", c["first"]), ("end", c["xml_end"]), ("in", 0), ("out", length)):
                    el(clip, k, v)
                f = el(clip, "file", id="file-" + c["id"])
                if ch == 1:
                    el(f, "name", Path(c["media"]).name)
                    el(
                        f,
                        "pathurl",
                        (destination / c["media"]).as_uri().replace("file:///", "file://localhost/", 1),
                    )
                    rate_tag(f)
                    el(f, "duration", length)
                    source_audio = el(el(f, "media"), "audio")
                    sample_format(source_audio)
                    el(source_audio, "channelcount", 2)
                st = el(clip, "sourcetrack")
                el(st, "mediatype", "audio")
                el(st, "trackindex", ch)
                for peer in (1, 2):
                    link = el(clip, "link")
                    el(link, "linkclipref", c["id"] + "-" + str(peer))
                    el(link, "mediatype", "audio")
                    el(link, "trackindex", lane * 2 + peer)
                    el(link, "clipindex", ci)
                    el(link, "groupindex", 1)
            el(track, "enabled", "TRUE")
            el(track, "locked", "FALSE")
            el(track, "outputchannelindex", ch)
    ET.indent(root)
    path.write_bytes(
        b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n'
        + ET.tostring(root, encoding="utf-8")
    )
    return True


def write_csv(path, clock, cues):
    columns = [
        "cue",
        "timeline_in",
        "timeline_out",
        "timeline_rate",
        "source",
        "hash",
        "source_edits_seconds",
        "speed",
        "gain_db",
        "transition",
        "fade_seconds",
        "purpose",
        "rationale",
        "hits",
        "alternative",
        "dry_handles",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        rows = csv.writer(f)
        rows.writerow(columns)
        for c in cues:
            rows.writerow(
                [
                    c["id"],
                    timecode(c["first"], clock),
                    timecode(c["last"], clock),
                    clock["rate"],
                    c.get("source", ""),
                    c["track"],
                    json.dumps(c.get("pieces", [])),
                    c.get("speed", ""),
                    c.get("gain_db", ""),
                    c["transition"]["type"],
                    c["transition"]["seconds"],
                    c["purpose"],
                    " ".join(c.get("reasons", [c.get("reason", "")])) + " " + c["transition"]["why"],
                    json.dumps(c["bindings"], ensure_ascii=False),
                    json.dumps(c.get("alternative"), ensure_ascii=False),
                    json.dumps(c.get("dry", [])),
                ]
            )


def render(job, plan_path, destination):
    destination = destination.resolve()
    if destination.exists():
        raise ValueError("Delivery already exists. Choose a new revision folder.")
    clock = read_json(job / "picture.json")
    if digest(clock["picture"]) != clock["sha256"]:
        raise ValueError("Locked reference changed; spot it in a new job.")
    plan = read_json(plan_path)
    validate(plan, clock)
    cues = plan["cues"]
    total = frame_sample(clock["frames"], clock)
    rate = float(Fraction(clock["rate"]))
    destination.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".score-render-") as td:
        work = Path(td)
        out = work / "delivery"
        for d in ("clips", "dry", "lanes"):
            (out / d).mkdir(parents=True)
        tracks = [sf.SoundFile(work / f"lane-{n}.wav", "w+", SR, 2, subtype="FLOAT") for n in range(2)]
        checks = []
        try:
            zero = np.zeros((SR, 2), np.float32)
            for tr in tracks:
                for p in range(0, total, SR):
                    tr.write(zero[: min(SR, total - p)])
            for i, c in enumerate(cues):
                c["id"] = f"cue-{i + 1:02}"
                if not c["track"]:
                    for h in c["bindings"]:
                        if h["hard"] and h["musical_action"] == "attack":
                            checks.append(
                                {
                                    "cue": c["id"],
                                    "picture_frame": h["frame"],
                                    "planned_error_frames": None,
                                    "detected_attack_error_frames": None,
                                }
                            )
                    continue
                first, end = frame_sample(c["first"], clock), frame_sample(c["last"], clock)
                incoming = c["transition"]
                nxt = cues[i + 1] if i + 1 < len(cues) else None
                outgoing = (
                    nxt["transition"]
                    if nxt and (nxt["track"] or nxt["transition"]["type"] == "music_out")
                    else {"type": "end", "seconds": 0.18}
                )
                tail = outgoing["seconds"] if outgoing["type"] in ("tail", "percussion") else 0
                tail = min(
                    tail,
                    (total - end) / SR,
                    max(0, (c["source_duration"] - c["pieces"][-1]["out"]) / c["speed"]),
                )
                if nxt:
                    tail = min(tail, (frame_sample(nxt["last"], clock) - end) / SR)
                audio, c["dry"] = source_audio(c, tail, out / "dry", c["id"])
                if c["speed"] != 1:
                    wav = work / "retime-in.wav"
                    sf.write(wav, audio, SR, subtype="FLOAT")
                    stretched = work / "retime-out.wav"
                    ffmpeg(
                        [
                            "-y",
                            "-i",
                            wav,
                            "-af",
                            f"rubberband=tempo={c['speed']:.10f}",
                            "-c:a",
                            "pcm_f32le",
                            stretched,
                        ]
                    )
                    audio = sf.read(stretched, dtype="float32", always_2d=True)[0]
                length = end - first + round(tail * SR)
                if len(audio) < length - 0.12 * SR:
                    raise ValueError(f"Decoded audio is unexpectedly short in {c['id']}")
                if len(audio) < length:
                    audio = np.pad(audio, ((0, length - len(audio)), (0, 0)))
                audio = audio[:length]
                fade(audio, incoming["seconds"] if incoming["type"] != "downbeat" else 0.002, True)
                fade(audio, tail or outgoing["seconds"], False)
                audio *= 10 ** (c["gain_db"] / 20)
                protected = plan.get("exposed_sounds", []) + (
                    plan["speech"] if c["protect_speech"] else []
                )
                if tail and nxt.get("protect_speech") and not c["protect_speech"]:
                    protected += [[max(a, end / SR), b] for a, b in plan["speech"] if b > end / SR]
                duck(audio, first, protected)
                for h in c["bindings"]:
                    if h["hard"] and h["musical_action"] == "attack":
                        target = frame_sample(h["frame"] + h["offset_frames"], clock) - first
                        checks.append(
                            {
                                "cue": c["id"],
                                "picture_frame": h["frame"],
                                "planned_error_frames": h.get("error_frames"),
                                "detected_attack_error_frames": measured_attack(audio, target, rate),
                            }
                        )
                c["lane"] = i % 2
                c["xml_end"] = min(
                    nxt["last"] if nxt else clock["frames"], c["last"] + math.ceil(tail * rate)
                )
                # No XML frame rounding can clip the final subframe portion of a decay.
                while c["xml_end"] < clock["frames"] and frame_sample(c["xml_end"], clock) < first + len(
                    audio
                ):
                    c["xml_end"] += 1
                padded = frame_sample(c["xml_end"], clock) - first
                if padded > len(audio):
                    audio = np.pad(audio, ((0, padded - len(audio)), (0, 0)))
                c["media"] = "clips/" + c["id"] + ".wav"
                sf.write(work / (c["id"] + ".wav"), audio, SR, subtype="FLOAT")
                tr = tracks[c["lane"]]
                tr.seek(first)
                old = tr.read(len(audio), dtype="float32", always_2d=True)
                tr.seek(first)
                tr.write(old + audio)
            premix = work / "mix.wav"
            for tr in tracks:
                tr.seek(0)
            with sf.SoundFile(premix, "w", SR, 2, subtype="FLOAT") as f:
                for p in range(0, total, SR):
                    n = min(SR, total - p)
                    f.write(sum(t.read(n, dtype="float32", always_2d=True) for t in tracks))
        finally:
            for tr in tracks:
                tr.close()
        peak = levels(premix)["true_peak_dbtp"]
        common = min(0, -1.1 - peak) if peak is not None else 0
        plan["common_gain_db"] = common
        pairs = [
            (premix, out / "score.wav"),
            *((work / f"lane-{i}.wav", out / "lanes" / f"Music-{i + 1}.wav") for i in range(2)),
        ]
        pairs.extend((work / (c["id"] + ".wav"), out / c["media"]) for c in cues if c["track"])
        for src, dst in pairs:
            with sf.SoundFile(src) as incoming, sf.SoundFile(dst, "w", SR, 2, subtype="PCM_24") as final:
                for block in incoming.blocks(blocksize=SR, dtype="float32"):
                    final.write(block * 10 ** (common / 20))
        residual = 0.0
        with (
            sf.SoundFile(out / "score.wav") as master,
            sf.SoundFile(pairs[1][1]) as a,
            sf.SoundFile(pairs[2][1]) as b,
        ):
            if min(len(master), len(a), len(b)) != total or max(len(master), len(a), len(b)) != total:
                raise ValueError("Exported sample counts disagree with the picture clock")
            for block in master.blocks(blocksize=SR):
                residual = max(
                    residual, float(np.max(np.abs(block - a.read(len(block)) - b.read(len(block)))))
                )
        if residual > 2 / 8388608:
            raise ValueError("The aligned lanes do not reconstruct the score")
        music_outs = audit_music_outs(cues, out / "score.wav", clock)
        joins = audit_joins(cues, work, clock)
        xml = xml_timeline(out / "timeline.xml", clock, cues, destination)
        xml_error = verify_interchange(out, destination, clock) if xml else None
        video_export(clock, job / "guide.wav", out / "preview.mp4", audio_filter=out / "score.wav")
        ffmpeg(["-i", out / "preview.mp4", "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"])
        streams = probe(
            out / "preview.mp4", "-count_frames", "-show_entries", "stream=codec_type,nb_read_frames"
        )["streams"]
        if (
            int(next(s for s in streams if s["codec_type"] == "video")["nb_read_frames"])
            != clock["frames"]
        ):
            raise ValueError("Preview frame count differs from the locked picture")
        flags = [
            f"{h['cue']}: listen at frame {h['picture_frame']}; transient detector could not confirm the hit within one frame."
            for h in checks
            if h["detected_attack_error_frames"] is None or abs(h["detected_attack_error_frames"]) > 1
        ]
        flags.extend(
            f"{h['cue']}: the source accent misses the locked picture hit."
            for h in checks
            if h["planned_error_frames"] is None or abs(h["planned_error_frames"]) > 1
        )
        flags.extend(
            f"{h['cue']} music out at frame {h['target_frame']}. {h['review']}"
            for h in music_outs
            if not h["verified"]
        )
        flags.extend(f"{j['to']} at frame {j['frame']}. {j['review']}" for j in joins if "review" in j)
        plan["issues"].extend(flags)
        plan["status"] = "draft" if plan["issues"] else "rendered"
        write_csv(out / "cues.csv", clock, cues)
        write_json(out / "score-plan.json", plan)
        report = {
            "status": plan["status"],
            "clock": plan["clock"],
            "samples": total,
            "sample_rate": SR,
            "channels": 2,
            "sample_format": "PCM_24",
            "lane_sum_error_lsb": round(residual * 8388608, 3),
            "score_levels": levels(out / "score.wav"),
            "hard_hit_checks": checks,
            "music_out_checks": music_outs,
            "join_checks": joins,
            "preview_full_decode": True,
            "xml_written": xml,
            "xml_readback_error_lsb": xml_error,
            "resolve_import": "unverified",
            "listening_review": "pending",
            "issues": plan["issues"],
            "origin": plan["origin"],
        }
        write_json(out / "verification.json", report)
        out.rename(destination)
    return report
