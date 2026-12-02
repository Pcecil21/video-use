"""Command-line engine behind the Codex DJ skill."""

import argparse
import json
import logging
import re
import sys
from importlib.metadata import version
from pathlib import Path

from filelock import FileLock, Timeout

from common import AUDIO_EXTENSIONS, app_home, read_json, run, time_label, tool
from common import write_json, write_text


def seconds(text):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([ms]?)", text.strip(), re.I)
    if not match:
        raise argparse.ArgumentTypeError("Use seconds, or append m for minutes (30m)")
    value = float(match[1]) * (60 if match[2].lower() == "m" else 1)
    if not 0 < value <= 7200:
        raise argparse.ArgumentTypeError("Duration must be positive and at most two hours")
    return value


def input_files(paths, *, preserve_repeats=False):
    files, seen = [], set()
    for path in paths:
        if not path.exists():
            raise ValueError(f"Input path does not exist: {path}")
        if path.is_dir():
            entries = sorted(p for p in path.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS)
            if not entries:
                raise ValueError(f"No supported audio files in {path}")
        else:
            entries = [path]
        for item in entries:
            safe_path = item.resolve(strict=True)
            if preserve_repeats or safe_path not in seen:
                seen.add(safe_path)
                files.append(safe_path)
    return files


def get_tracks(files, cache, annotations, allow_skip=False):
    from analysis import analyze

    tracks, warnings, identities = [], [], set()
    names = {path.name.casefold() for path in files}
    ambiguous = {name for name in names if sum(p.name.casefold() == name for p in files) > 1}
    for path in files:
        full_name, filename = str(path).casefold(), path.name.casefold()
        if filename in ambiguous and filename in annotations and full_name not in annotations:
            raise ValueError(f"Use the full path to annotate duplicate basename {path.name}")
        annotation = annotations.get(full_name, annotations.get(filename))
        try:
            track = analyze(path, cache, annotation)
        except (OSError, ValueError, RuntimeError) as error:
            if not allow_skip:
                raise ValueError(f"{path.name}: {error}") from error
            warnings.append(f"Skipped {path.name}: {error}")
            continue
        if track["sha256"] in identities and allow_skip:
            warnings.append(f"Skipped the byte-identical duplicate {path.name}.")
            continue
        identities.add(track["sha256"])
        tracks.append(track)
    return tracks, warnings


def add_stems(track, cache, roles):
    from analysis import separate, stem_warnings

    result = separate(Path(track["path"]), cache)
    track["stems"] = {role: str(Path(result["stems"][role]).resolve()) for role in roles}
    for key in ("diagnostics", "model", "weights_sha256"):
        if key in result:
            track[key] = result[key]
    track["stem_hashes"] = {role: result["stem_hashes"][role] for role in roles}
    track["stem_durations"] = {role: result["duration"] for role in roles}
    track["stem_quality"] = {role: finding for role, finding in result.get("stem_quality", {}).items()
                             if role in roles}
    track["warnings"] += stem_warnings(result["diagnostics"], track["stem_quality"], roles)


def label_track(track):
    return Path(track["path"]).name.replace("|", "\\|").replace("\n", " ")


def _number(value):
    return "Unknown" if value is None else f"{value:.2f}"


def markdown(plan):
    bpm = plan.get("bpm")
    tempo = "Varies by cue" if bpm is None and any(c.get("output_bpm") for c in plan["clips"]) else _number(bpm)
    lines = [f"# {plan['mode'].replace('-', ' ').title()} mix plan", "",
             f"**Duration** {time_label(plan['duration'])}  ",
             f"**Tempo** {tempo}" + (" BPM" if bpm is not None else ""), ""]
    if plan.get("brief"):
        lines += [f"**Direction** {str(plan['brief']).replace(chr(10), ' ')}", ""]
    if plan.get("estimated_peak_at") is not None:
        lines += [f"**Energy peak estimate** {time_label(plan['estimated_peak_at'])}", ""]
    tracks = plan["tracks"]
    if tracks:
        lines += ["## Source tracks", "",
                  "| # | Track | BPM | Key | Grid confidence | Key confidence |",
                  "| --- | --- | ---: | --- | ---: | ---: |"]
        for i, track in enumerate(tracks, 1):
            lines.append(f"| {i} | {label_track(track)} | {_number(track.get('bpm'))} | "
                         f"{track.get('key') or 'Unknown'} | {track.get('grid_confidence', 0):.2f} | "
                         f"{track.get('key_confidence', 0):.2f} |")
        lines.append("")
    if plan["clips"]:
        lines += ["## Cue order", "",
                  "| At | Length | Track | Role | Source in | Source out | BPM | Speed | Pitch | Fades in/out |",
                  "| --- | --- | --- | --- | --- | --- | ---: | ---: | ---: | --- |"]
        for clip in sorted(plan["clips"], key=lambda c: c["at"]):
            length = clip["duration"]
            speed = (clip["source_out"] - clip["source_in"]) / length
            lines.append(
                f"| {time_label(clip['at'])} | {time_label(length)} | "
                f"{label_track(tracks[clip['track']])} | {clip.get('stem', 'full')} | "
                f"{time_label(clip['source_in'])} | {time_label(clip['source_out'])} | "
                f"{_number(clip.get('output_bpm', bpm))} | {speed:.3f}× | {clip.get('pitch_semitones', 0):+g} st | "
                f"{clip.get('fade_in', 0):.2f}s / {clip.get('fade_out', 0):.2f}s |"
            )
        lines.append("")
    if plan.get("transitions"):
        lines += ["## Transitions and compatibility", ""]
        for row in plan["transitions"]:
            note = row.get("reason") or row.get("note") or row.get("notes") or row.get("why") or ""
            extras = [row.get(key) for key in ("tempo_match", "key_compatibility") if row.get(key)]
            if row.get("from_bar") and row.get("to_bar"):
                extras.append(f"Bar {row['from_bar']} into bar {row['to_bar']}.")
            text = " ".join(str(s) for s in [note, *extras] if s)
            lines.append(f"- **{time_label(row.get('at', 0))} · {row.get('type', 'Cue')}** {text}")
        lines.append("")
    if plan.get("beat"):
        beat = plan["beat"]
        lines += ["## Original production", "",
                  f"**Tempo and key** {beat['bpm']:g} BPM, {beat['key']}, {beat['meter']}/4.",
                  f"**Palette** {', '.join(beat['palette'])}.",
                  f"**Loop** {beat['loop_bars']} bars.", ""]
        for section in beat["sections"]:
            lines.append(f"- Bars {section['first_bar'] + 1}–{section['first_bar'] + section['bars']} · {section['name']}")
        lines.append("")
    if plan.get("warnings"):
        lines += ["## Review notes", ""]
        lines += [f"- {w}" for w in dict.fromkeys(plan["warnings"])]
        lines.append("")
    return "\n".join(lines)


def vocal_beat(beat, track, args, warnings):
    from rendering import finite

    at = args.vocal_offset if args.vocal_offset is not None else 0
    first = args.vocal_in if args.vocal_in is not None else 0
    finite(first, "Vocal source in", 0, track["duration"])
    finite(at, "Vocal position", 0, beat["duration"])
    speed = 1.0
    if track.get("bpm") and track["grid_confidence"] >= 0.55:
        candidates = [v for v in [track["bpm"], *track.get("bpm_alternatives", [])] if v]
        pulse = min(candidates, key=lambda v: abs(v / beat["bpm"] - 1))
        candidate = beat["bpm"] / pulse
        if 0.88 <= candidate <= 1.12:
            speed = candidate
        else:
            warnings.append("The vocal grid differs too much from the selected tempo for a clean automatic warp. Check the phrasing.")
    else:
        warnings.append("The vocal had no reliable beat grid. Its native timing and the requested start were used. Check the phrasing.")
    if track.get("key") and track["key"] != beat["key"]:
        warnings.append(f"Vocal key estimate is {track['key']} against {beat['key']}. Audition the harmony.")
    length = min(beat["duration"] - at, (track["duration"] - first) / speed)
    if length < 0.10:
        raise ValueError("The selected vocal span is too short or outside the arrangement")
    base = {"track": 0, "stem": "full", "pitch_semitones": 0, "gain_db": -10.0}
    clips = [dict(base, at=at, source_in=first, source_out=first + length * speed, duration=length,
                  fade_in=0.015, fade_out=min(0.18, length / 3))]
    transitions = [{"at": at, "type": "Vocal entry", "reason": "Place the vocal at the chosen timeline position."}]
    if args.vocal_build:
        beat_seconds = 60 / beat["bpm"]
        if at < beat_seconds * 4:
            raise ValueError("A vocal build needs a vocal offset at least one bar into the arrangement")
        # First beat is repeated, then halved and quartered in the final beat.
        cells = [(0, 1), (1, 1), (2, 0.5), (2.5, 0.5), (3, 0.25), (3.25, 0.25), (3.5, 0.25)]
        build_in = at - beat_seconds * 4
        for offset, fraction in cells:
            span = min(beat_seconds * fraction, length)
            clips.append(dict(base, at=build_in + offset * beat_seconds, source_in=first,
                              source_out=first + span * speed, duration=span,
                              fade_in=0.008, fade_out=0.025, gain_db=-14.0))
        transitions.insert(0, dict(at=build_in, type="Vocal build",
                                   reason="Repeat a vocal fragment at progressively shorter beat divisions."))
    return clips, transitions


def options_for(args):
    return {key: getattr(args, key) for key in
            ("bpm", "key", "style", "bars", "loop_bars", "seed", "brief", "duration", "transition_bars",
             "allow_pitch", "keep_order", "allow_repeat", "add_beat", "vocal_offset", "vocal_in", "backing_in",
             "peak_fraction", "crossfade_cuts")
            if getattr(args, key, None) is not None}


def make_plan(args, cache):
    from rendering import finite

    if args.bpm is not None:
        finite(args.bpm, "Tempo", 25, 350)
    if args.peak_fraction is not None:
        finite(args.peak_fraction, "Energy peak position", 0, 1)
    finite(args.target_lufs, "Target loudness", -28, -6)
    finite(args.ceiling_dbtp, "True-peak ceiling", -6, -0.2)
    annotations = read_json(args.annotations) if args.annotations else {}
    if not isinstance(annotations, dict) or any(not isinstance(entry, dict) for entry in annotations.values()):
        raise ValueError("Annotations must map audio paths or filenames to dictionaries")
    annotations = {k.casefold(): v for k, v in annotations.items()}
    options = options_for(args)
    options["direction"] = args.brief
    require_all = getattr(args, "require_all", False)
    if require_all and (args.mode not in {"club", "open-format"} or not args.keep_order):
        raise ValueError("--require-all requires an ordered club or open-format set.")
    files = input_files(args.inputs, preserve_repeats=require_all)
    beat = None
    if args.mode == "beat":
        from beats import beat_plan

        if args.instrumental or args.add_beat or (args.vocals and files) or len(files) > 1:
            raise ValueError("Beat mode takes at most one optional vocal file")
        if args.vocals:
            files = input_files([args.vocals])
        if args.vocal_build and not files:
            raise ValueError("A vocal build requires a vocal file")
        tracks, warnings = get_tracks(files, cache, annotations)
        if tracks and not args.key and tracks[0].get("key") and tracks[0]["key_confidence"] >= 0.6:
            options["key"] = tracks[0]["key"]
        if args.duration is not None:
            raise ValueError("Use --bars for original beat length")
        beat = beat_plan(options)
        clips, transitions = vocal_beat(beat, tracks[0], args, warnings) if tracks else ([], [])
        plan = {"duration": beat["duration"], "bpm": beat["bpm"], "clips": clips,
                "transitions": transitions, "warnings": []}
    else:
        from planning import plan_mix

        if args.vocal_build:
            raise ValueError("--vocal-build applies to original beats")
        if args.add_beat and args.mode != "remix":
            raise ValueError("--add-beat applies to a single-song remix")
        supplied = bool(args.vocals or args.instrumental)
        if supplied:
            if args.mode != "mashup" or not (args.vocals and args.instrumental) or files:
                raise ValueError("For supplied mashup stems, pass --vocals and --instrumental together")
            files = input_files([args.vocals, args.instrumental])
        tracks, warnings = get_tracks(files, cache, annotations, args.mode in {"club", "open-format"} and not require_all)
        if options.get("crossfade_cuts"):
            if args.mode not in {"club", "open-format"}:
                raise ValueError("--crossfade-cuts requires a set.")
            from analysis import edge_quiet_seconds

            for index, track in enumerate(tracks):
                if index > 0 or not args.keep_order:
                    track["quiet_intro_seconds"] = edge_quiet_seconds(track, tail=False)
                if index < len(tracks) - 1 or not args.keep_order:
                    track["quiet_outro_seconds"] = edge_quiet_seconds(track, tail=True)
        if args.mode == "mashup":
            if len(tracks) != 2:
                raise ValueError("Mashup needs exactly two files in vocal-source, backing-source order")
            if tracks[0]["sha256"] == tracks[1]["sha256"]:
                raise ValueError("Mashup needs two distinct sources")
            for track, role in zip(tracks, ("vocals", "instrumental")):
                if supplied:
                    track["stems"] = {role: track["path"]}
                    track["stem_hashes"] = {role: track["sha256"]}
                else:
                    try:
                        add_stems(track, cache, [role])
                    except (OSError, RuntimeError, ValueError) as exc:
                        raise ValueError(
                            f"Could not extract {role} from {Path(track['path']).name}. "
                            f"Supply clean stems or select another source. {exc}"
                        ) from exc
            warnings.append("Audition the mashup preview for vocal bleed, pickups and chord fit before extending the pair.")
        if args.mode == "remix" and args.add_beat and len(tracks) == 1:
            try:
                add_stems(tracks[0], cache, ["vocals", "bass", "other"])
            except (OSError, RuntimeError, ValueError) as exc:
                warnings.append(f"Stem separation failed. Used the original recording beneath the new drums. {exc}")
        plan = plan_mix(args.mode, tracks, options)
        if plan.get("add_beat"):
            from beats import beat_plan

            if tracks[0].get("meter") != 4:
                raise ValueError("The original drum bed needs a confirmed 4/4 meter. Run the phrase remix without a drum bed for other meters.")
            bpm = plan.get("bpm") or 124
            beats = plan["duration"] * bpm / 60
            bed_bars = max(4, int(-(-beats // 4)))
            if bed_bars > 256:
                raise ValueError("The new drum bed exceeds 256 bars. Choose a shorter remix.")
            beat = beat_plan(dict(options, bpm=bpm, bars=bed_bars,
                                  key=args.key or tracks[0].get("key") or "A minor"))
    for track in tracks:
        warnings += [f"{Path(track['path']).name}: {w}" for w in track.get("warnings", [])]
    warnings += plan.get("warnings", [])
    plan.update(version=1, mode=args.mode, brief=args.brief, tracks=tracks,
                warnings=list(dict.fromkeys(warnings)), beat=beat,
                status=plan.get("status", "ready"), target_lufs=args.target_lufs,
                ceiling_dbtp=args.ceiling_dbtp)
    return plan


def main():
    parser = argparse.ArgumentParser(description="Plan and render a DJ mix on this PC.")
    parser.add_argument("--cache", type=Path, default=app_home() / "cache")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="Report Windows renderer and dependency versions")
    warm = commands.add_parser("warm-models", help="Load approved checkpoints into the local cache")
    warm.add_argument("--beats-only", action="store_true")
    probe = commands.add_parser("analyze", help="Analyze supplied files without playing or editing them")
    probe.add_argument("inputs", type=Path, nargs="+")
    plan = commands.add_parser("plan", help="Save the editorial plan before rendering any output")
    plan.add_argument("inputs", type=Path, nargs="*")
    plan.add_argument("--mode", choices=["club", "open-format", "remix", "mashup", "beat"], required=True)
    plan.add_argument("--job", type=Path, required=True)
    plan.add_argument("--brief", default="")
    plan.add_argument("--annotations", type=Path)
    plan.add_argument("--duration", type=seconds)
    plan.add_argument("--bpm", type=float)
    plan.add_argument("--key")
    plan.add_argument("--transition-bars", type=int)
    plan.add_argument("--peak-fraction", type=float)
    plan.add_argument("--keep-order", action="store_true")
    plan.add_argument("--require-all", action="store_true", help="Include every ordered entry, including repeats, or stop.")
    plan.add_argument("--crossfade-cuts", action="store_true", help="Use a brief overlap for weak joins in a free-length set.")
    plan.add_argument("--allow-repeat", action="store_true")
    plan.add_argument("--preserve-key", dest="allow_pitch", action="store_false")
    plan.add_argument("--add-beat", action="store_true")
    plan.add_argument("--style")
    plan.add_argument("--bars", type=int)
    plan.add_argument("--loop-bars", type=int)
    plan.add_argument("--seed", type=int)
    plan.add_argument("--vocals", type=Path)
    plan.add_argument("--instrumental", type=Path)
    plan.add_argument("--vocal-in", type=float)
    plan.add_argument("--backing-in", type=float)
    plan.add_argument("--vocal-offset", type=float)
    plan.add_argument("--vocal-build", action="store_true")
    plan.add_argument("--target-lufs", type=float, default=-12)
    plan.add_argument("--ceiling-dbtp", type=float, default=-1)
    for action in ("render", "preview"):
        render_parser = commands.add_parser(action)
        render_parser.add_argument("--plan", type=Path, required=True)
        render_parser.add_argument("--out", type=Path, required=True)
        if action == "preview":
            render_parser.add_argument("--at", type=float, default=0)
            render_parser.add_argument("--length", type=seconds, default=25)
    args = parser.parse_args()
    cache = args.cache.resolve()
    if args.command == "doctor":
        tools = {}
        for name in ("ffmpeg", "ffprobe", "rubberband", "csound"):
            exe = tool(name, required=False)
            if exe:
                run([exe, "-version" if name.startswith("ff") else "--version"])
            tools[name] = exe
        result = {"python": sys.version.split()[0], "tools": tools, "ready": all(tools.values()),
                  "packages": {name: version(name) for name in ("torch", "torchaudio", "beat-this", "librosa", "soundfile")},
                  "cache": str(cache)}
    elif args.command == "warm-models":
        from analysis import warm_models

        warm_models(not args.beats_only)
        result = {"status": "ready"}
    elif args.command == "analyze":
        tracks, warnings = get_tracks(input_files(args.inputs), cache, {}, True)
        result = {"tracks": tracks, "warnings": warnings}
    elif args.command == "plan":
        job = args.job.resolve()
        job.mkdir(parents=True, exist_ok=True)
        with FileLock(job / ".plan.lock", timeout=0):
            if (job / "mix-plan.json").exists():
                raise ValueError(f"A plan already exists in {job}. Choose a new job folder.")
            record = make_plan(args, cache)
            write_text(job / "mix-plan.md", markdown(record))
            write_json(job / "mix-plan.json", record)
        result = {"status": record["status"], "mode": record["mode"], "duration": record["duration"],
                  "plan": str(job / "mix-plan.json"), "readable": str(job / "mix-plan.md"),
                  "warnings": record["warnings"]}
    else:
        from rendering import render

        data = read_json(args.plan)
        result = render(data, args.out.resolve(),
                        (args.at, args.length) if args.command == "preview" else None)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 1 if result.get("ready") is False or result.get("status") == "blocked" else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.WARNING)
    try:
        sys.exit(main())
    except (KeyError, ValueError, OSError, RuntimeError, Timeout) as exc:
        sys.exit(f"dj-mix: {exc}")
