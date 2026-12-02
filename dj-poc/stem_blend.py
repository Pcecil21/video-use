"""Split two local recordings and render an eight-bar backing swap."""

from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
import time
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf

from audio_analysis import RATE as ANALYSIS_RATE, _key, analyze
from dj_blend import RATE, command, compatibility, make_plan, need_tool, sample, save_report, source_stamp, source_summary
from stem_render import VOCAL_POSTROLL, render_stem_blend
from stem_separation import HDemucs


def decode(path, target):
    command(need_tool("ffmpeg"), "-v", "error", "-xerror", "-i", path, "-map", "0:a:0",
            "-ar", RATE, "-ac", 2, "-c:a", "pcm_f32le", target)
    return sf.info(target).frames


def analyze_source(path, decoded, window, work):
    full = analyze(path)
    full["path"] = str(path)
    if window is None:
        return full, full, 0
    start, end = map(sample, window)
    with sf.SoundFile(decoded) as source:
        if not 0 <= start < end <= len(source) or end - start < RATE:
            raise ValueError(f"{path.name}: the analysis window must be inside the file and at least one second long.")
        source.seek(start)
        audio = source.read(end - start, dtype="float32", always_2d=True)
    sf.write(work, audio, RATE, subtype="FLOAT")
    section = analyze(work)
    section["path"] = str(path)
    return full, section, start


def key_estimate(audio):
    mono = audio.mean(axis=1)
    if np.max(np.abs(mono)) < 1e-5:
        return {"key": None, "key_confidence": 0.0}
    mono = librosa.resample(mono, orig_sr=RATE, target_sr=ANALYSIS_RATE)
    key, confidence = _key(mono)
    return {"key": key, "key_confidence": confidence}


def postroll(plan, args):
    if args.handoff == "adaptive" or args.handoff_at is not None:
        return min(VOCAL_POSTROLL, plan["incoming_tail_samples"])
    return 0


def render_review(report, render):
    report["render"] = render
    handoff = render["vocal_handoff"]["switch_seconds"]
    outgoing_start = report["tracks"][0]["render_excerpt_source_seconds"][0]
    report["audition"] = {
        "status": "listening_pending",
        "key_relationship": report["overlap_keys"]["relationship"],
        "overlap_seconds": [render["overlap_start_seconds"], render["overlap_end_seconds"]],
        "handoff_seconds": handoff,
        "outgoing_handoff_source_seconds": round(outgoing_start + handoff, 6),
        "listen_for": ["Competing chords and vocal bleed over the overlap",
                       "A cut syllable, residual vocal or missing reverb at the handoff"],
    }


def rerender(args, directory, report):
    started = time.perf_counter()
    source_report = args.reuse_report.resolve(strict=True)
    original = json.loads(source_report.read_text(encoding="utf-8"))
    if not isinstance(original, dict) or original.get("status") != "rendered" or len(original.get("tracks", [])) != 2:
        raise ValueError("Select a completed two-track stem render report.")
    plan = original["plan"]
    selected = []
    for i, track in enumerate(original["tracks"]):
        start, end = map(sample, track["render_excerpt_source_seconds"])
        pair = []
        for role in ("vocal", "instrumental"):
            path = Path(track["stem_files"][role])
            with sf.SoundFile(path) as stem:
                if (stem.samplerate != RATE or stem.channels != 2 or len(stem) != track["decoded_frames"]
                        or not 0 <= start < end <= len(stem)):
                    raise ValueError(f"Saved stem does not match report: {path.name}")
                limit = min(len(stem), end + postroll(plan, args)) if i == 0 and role == "vocal" else end
                stem.seek(start)
                pair.append(stem.read(limit - start, dtype="float32", always_2d=True))
        selected.append(tuple(pair))
    report.update({key: original[key] for key in ("sources", "plan", "tracks", "separator",
                                                  "full_track_key_relationship", "overlap_keys")})
    report["reused_stems_from"] = str(source_report)
    render = render_stem_blend(plan, directory, *selected, need_tool("rubberband"),
                               handoff=args.handoff, handoff_at=args.handoff_at)
    render_review(report, render)
    report.update(status="rendered", elapsed_seconds=round(time.perf_counter() - started, 2))
    save_report(directory / "report.json", report)


def run(args, directory, report, separator_type=HDemucs):
    started = time.perf_counter()
    rubberband = need_tool("rubberband")
    sources = [args.first.resolve(strict=True), args.second.resolve(strict=True)]
    if sources[0] == sources[1] or not all(source.is_file() for source in sources):
        raise ValueError("Provide two different local audio files.")
    stamps = [source_stamp(source) for source in sources]
    report["sources"] = [str(source) for source in sources]
    windows = (args.window1, args.window2)
    with tempfile.TemporaryDirectory(prefix=".stem-blend-", dir=directory) as scratch:
        work = Path(scratch)
        decoded = [work / f"source{i}.wav" for i in (1, 2)]
        planning_tracks, adjustments = [], []
        for i, (source, target, window) in enumerate(zip(sources, decoded, windows, strict=True), 1):
            frames = decode(source, target)
            full, section, offset = analyze_source(source, target, window, work / f"analysis{i}.wav")
            planning_tracks.append(section)
            adjustments.append(offset)
            report["tracks"].append({"source": source_summary(full), "decoded_frames": frames,
                                     "timing_analysis": source_summary(section) if window else None})
            # The existing planner takes anchor seconds on its analysis file clock.
            anchor = getattr(args, f"phrase{i}")
            if anchor is not None:
                setattr(args, f"phrase{i}", anchor - offset / RATE)
            print(f"Track {i}: {source.name} | {section['bpm']} BPM | full-track key "
                  f"{full['key'] or 'unknown'} ({full['key_confidence']:.2f})", flush=True)
        report["full_track_key_relationship"] = compatibility(*(track["source"] for track in report["tracks"]))
        plan = make_plan(*planning_tracks, args)
        report["plan"] = plan
        lengths = (plan["outgoing_lead_samples"] + plan["overlap_samples"],
                   plan["map"][-1][0] + sample(plan["track2"]["context"] - plan["track2"]["end"]))
        cue_info = []
        for i, (offset, length) in enumerate(zip(adjustments, lengths, strict=True), 1):
            cue = plan[f"track{i}"]
            source_start = offset + sample(cue["context"] if i == 1 else cue["start"])
            cue_info.append((source_start, length))
            report["tracks"][i-1].update({"analysis_offset_seconds": offset / RATE,
                "phrase_source_seconds": [offset / RATE + cue[mark] for mark in ("start", "end")],
                "render_excerpt_source_seconds": [source_start / RATE, (source_start + length) / RATE]})
        report["status"] = "planned"
        save_report(directory / "report.json", report)

        separator = separator_type(device=args.device, threads=args.threads)
        report["separator"] = separator.metadata
        selected = []
        pending = []
        for i, (target, bounds) in enumerate(zip(decoded, cue_info, strict=True), 1):
            print(f"Separating full track {i} on {args.device}...", flush=True)
            mix, fs = sf.read(target, dtype="float32", always_2d=True)
            vocal, instrumental, metrics = separator.separate(mix, fs)
            start, length = bounds
            if any(stem.shape != mix.shape or not np.isfinite(stem).all() for stem in (vocal, instrumental)):
                raise ValueError(f"Track {i}: the separator returned invalid or misaligned stems.")
            if not 0 <= start <= start + length <= len(mix):
                raise ValueError(f"Track {i}: the planned cue falls outside the decoded source.")
            for name, stem in (("vocal", vocal), ("instrumental", instrumental)):
                wav = work / f"track{i}-{name}.wav"
                sf.write(wav, stem, RATE, subtype="FLOAT")
                if sf.info(wav).frames != len(mix):
                    raise ValueError(f"Track {i}: saved {name} stem has the wrong length.")
                pending.append(wav)
            extension = postroll(plan, args) if i == 1 else 0
            selected.append((vocal[start:start + length + extension].copy(),
                             instrumental[start:start + length].copy()))
            report["tracks"][i-1]["separation"] = metrics
            print(f"Track {i} separated.", flush=True)
            save_report(directory / "report.json", report)
            del mix, vocal, instrumental, stem

        lead, overlap = plan["outgoing_lead_samples"], plan["overlap_samples"]
        outgoing_vocal = key_estimate(selected[0][0][lead:lead + overlap])
        incoming_backing = key_estimate(selected[1][1][:plan["map"][-1][0]])
        report["overlap_keys"] = {
            "outgoing_vocal": outgoing_vocal, "incoming_instrumental": incoming_backing,
            "relationship": compatibility(outgoing_vocal, incoming_backing),
        }
        print(report["overlap_keys"]["relationship"], flush=True)
        render = render_stem_blend(plan, work, *selected, rubberband,
                                   handoff=args.handoff, handoff_at=args.handoff_at)
        if any(source_stamp(path) != stamp for path, stamp in zip(sources, stamps, strict=True)):
            raise ValueError("A source changed during analysis or separation.")
        for wav in [*pending, *(work / name for name in ("blend.wav", "vocal-lane.wav", "instrumental-lane.wav"))]:
            wav.rename(directory / wav.name)
        for field in ("file", "vocal_lane", "instrumental_lane"):
            render[field] = str(directory / Path(render[field]).name)
        for number, track in enumerate(report["tracks"], 1):
            track["stem_files"] = {role: str(directory / f"track{number}-{role}.wav")
                                   for role in ("vocal", "instrumental")}
        render_review(report, render)
        report["status"] = "rendered"
        report["elapsed_seconds"] = round(time.perf_counter() - started, 2)
        save_report(directory / "report.json", report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", nargs="?", type=Path)
    parser.add_argument("second", nargs="?", type=Path)
    parser.add_argument("--out", type=Path, help="New directory for the blend, its stems and report")
    parser.add_argument("--reuse-report", type=Path, help="Rerender using saved stems and a completed report")
    parser.add_argument("--handoff", choices=("fixed", "adaptive"), default="fixed",
                        help="Hand off at the phrase boundary or look for a nearby vocal gap")
    parser.add_argument("--handoff-at", type=float, help="Override the vocal switch in rendered blend seconds")
    parser.add_argument("--device", default="cpu", choices=("cpu", "cuda"))
    parser.add_argument("--threads", default=4, type=int, help="Torch CPU threads")
    parser.add_argument("--warm-model", action="store_true", help="Download and load the public model weights")
    for i in (1, 2):
        parser.add_argument(f"--bpm{i}", type=float, help="Confirmed BPM if detection is ambiguous")
        parser.add_argument(f"--phrase{i}", type=float, help="Confirmed phrase start in original source seconds")
        parser.add_argument(f"--window{i}", type=float, nargs=2, metavar=("START", "END"),
                            help="Restrict phrase analysis to this source range, in seconds")
    parser.add_argument("--meter", type=int, choices=range(2, 13), help="Confirmed shared beats per bar")
    parser.add_argument("--max-change", type=float, default=12, help="Maximum speed change in percent")
    args = parser.parse_args()
    if args.threads < 1 or not 0 <= args.max_change <= 40:
        parser.error("Use a positive thread count and a speed limit from 0 to 40 percent.")
    if args.warm_model:
        print(HDemucs(device=args.device, threads=args.threads).metadata)
        return 0
    if not args.out or (args.reuse_report and (args.first or args.second)) or (
            not args.reuse_report and not (args.first and args.second)):
        parser.error("Provide --out NEW_DIRECTORY and either two audio files or --reuse-report.")
    if args.reuse_report and any(value is not None for value in (args.bpm1, args.bpm2, args.phrase1,
                                                                 args.phrase2, args.window1, args.window2, args.meter)):
        parser.error("--reuse-report uses the saved tempo, meter and phrase timing.")
    if args.handoff_at is not None:
        if not math.isfinite(args.handoff_at) or args.handoff_at < 0:
            parser.error("--handoff-at requires a finite nonnegative time in blend seconds.")
        args.handoff_at = sample(args.handoff_at)
    for number in (1, 2):
        for option in (f"bpm{number}", f"phrase{number}", f"window{number}"):
            value = getattr(args, option)
            if value is not None and not all(map(math.isfinite, value if isinstance(value, list) else [value])):
                parser.error(f"--{option} requires finite numbers.")
    directory = args.out.resolve()
    directory.mkdir(parents=True, exist_ok=False)
    report = {"status": "analyzing", "tracks": []}
    try:
        if args.reuse_report:
            try:
                rerender(args, directory, report)
            except (KeyError, TypeError) as exc:
                raise ValueError(f"Could not read the saved stem report: {exc}") from exc
        else:
            run(args, directory, report)
    except (ValueError, OSError, RuntimeError, ImportError) as exc:
        report.update(status="blocked", reason=str(exc))
        save_report(directory / "report.json", report)
        raise
    print(f"Rendered {directory / 'blend.wav'}", flush=True)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    try:
        raise SystemExit(main())
    except (ValueError, OSError, RuntimeError, ImportError) as error:
        print(f"Stem blend stopped. {error}", file=sys.stderr)
        raise SystemExit(2)
