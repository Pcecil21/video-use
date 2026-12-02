"""Command line entry point for the Claude Code scoring skill."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

from media import read_json, write_json


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Score a locked picture from an audio-only local library."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("doctor", "index", "estimate", "spot", "detail", "strip", "plan", "render", "score"):
        p = sub.add_parser(name)
        if name in ("spot", "detail", "strip", "plan", "render", "score"):
            p.add_argument("--job", type=Path, required=True)
        if name in ("index", "plan", "score"):
            p.add_argument("--library", type=Path, required=True)
            p.add_argument("--db", type=Path)
        if name in ("estimate", "spot", "score"):
            p.add_argument("--picture", type=Path, required=True)
            p.add_argument("--fps", help="Resolve timeline rate, e.g. 30000/1001")
            p.add_argument("--start-tc")
        if name in ("spot", "score"):
            p.add_argument("--guide", type=Path)
            p.add_argument("--markers", type=Path)
        if name in ("spot", "detail", "score"):
            p.add_argument("--brief", default="")
            p.add_argument("--model", default="gemini-3.5-flash-lite")
        if name == "spot":
            p.add_argument(
                "--observations",
                type=Path,
                help="Import a supplied observation JSON with explicit provenance.",
            )
        if name in ("detail", "strip"):
            p.add_argument("--start", type=float, required=True)
            p.add_argument("--end", type=float, required=True)
        if name in ("render", "score", "strip"):
            p.add_argument("--out", type=Path, required=True)
        if name == "plan":
            p.add_argument("--sheet", type=Path)
        if name == "render":
            p.add_argument("--edit", type=Path)
    args = parser.parse_args(argv)
    if args.command in ("score", "render") and args.out.exists():
        raise ValueError("Delivery already exists. Choose a new revision folder.")
    if hasattr(args, "job"):
        args.job = args.job.resolve()
        if args.command in ("spot", "score"):
            args.job.mkdir(parents=True, exist_ok=True)
        elif not args.job.is_dir():
            raise ValueError("This scoring job does not exist")
        from filelock import FileLock, Timeout

        try:
            with FileLock(args.job / ".score-job.lock", timeout=0):
                return execute(args)
        except Timeout as exc:
            raise ValueError(
                "Another scoring command is using this job. Retry after it finishes."
            ) from exc
    return execute(args)


def execute(args):
    if hasattr(args, "library"):
        from library import default_db

        args.library = args.library.resolve(strict=True)
        args.db = args.db or default_db()
        if hasattr(args, "job") and (
            args.job.is_relative_to(args.library)
            or (hasattr(args, "out") and args.out.resolve().is_relative_to(args.library))
        ):
            raise ValueError("Keep score jobs and rendered audio outside the indexed library.")
    name = args.command
    if name == "doctor":
        from importlib.metadata import version

        return {
            "python": sys.version.split()[0],
            "ffmpeg": shutil.which("ffmpeg"),
            "ffprobe": shutil.which("ffprobe"),
            "gemini_key_present": bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")),
            "packages": {
                k: version(k)
                for k in ("beat-this", "transformers", "google-genai", "scenedetect", "silero-vad")
            },
        }
    if name in ("index", "score"):
        from library import index_library

        index = index_library(args.library, args.db)
        if name == "index":
            return index
        if index["errors"]:
            print(json.dumps({"index_warnings": index["errors"]}, ensure_ascii=False), file=sys.stderr)
        if index["reused"] + index["analyzed"] == 0:
            raise ValueError("The library has no usable recordings")
    if name == "estimate":
        from media import picture_clock
        from spotting import chapters, estimate

        c = picture_clock(args.picture, args.fps, args.start_tc)
        costs = [estimate(b - a) for a, b, _, _ in chapters(c["duration"])]
        return {
            "duration": c["duration"],
            "chapters": len(costs),
            "estimated_usd": round(sum(costs), 5),
            "model": "gemini-3.5-flash-lite",
            "assumptions": "1 fps high, 1000 text in and 2000 billed output tokens per chapter",
        }
    if name in ("spot", "score"):
        from spotting import Observation, local_evidence, observe, prepare, spot

        c = prepare(args.picture, args.job, args.guide, args.fps, args.start_tc)
        local = local_evidence(c, args.job)
        if getattr(args, "observations", None):
            supplied = read_json(args.observations)
            if supplied["picture_hash"] != c["sha256"] or not str(supplied.get("origin", "")).strip():
                raise ValueError("Supplied observations require a matching picture hash and provenance")
            obs = [
                (
                    0,
                    0,
                    c["duration"],
                    Observation.model_validate(supplied["observation"]),
                    str(args.observations.resolve()),
                )
            ]
            origin = "imported: " + supplied["origin"]
        else:
            obs = observe(c, args.job, args.brief, args.model)
            origin = "gemini: " + args.model
        sheet = spot(c, args.job, obs, local, read_json(args.markers) if args.markers else [], origin)
        if name == "spot":
            return {
                "spotting": str(args.job / "spotting.json"),
                "origin": sheet["origin"],
                "regions": len(sheet["regions"]),
                "hits": len(sheet["hits"]),
            }
    if name in ("detail", "strip"):
        from spotting import frame_strip, observe

        c = read_json(args.job / "picture.json")
        if name == "strip":
            frame_strip(c, args.start, args.end, args.out)
            return {"strip": str(args.out)}
        rows = observe(c, args.job, args.brief, args.model, (args.start, args.end))
        return {
            "picture_offset_seconds": args.start,
            "review": rows[0][3].model_dump(),
            "receipt": rows[0][4],
        }
    if name in ("plan", "score"):
        from library import load_tracks
        from planning import build

        c = read_json(args.job / "picture.json")
        sheet = read_json(getattr(args, "sheet", None) or args.job / "spotting.json")
        plan = build(c, sheet, load_tracks(args.library, args.db, sheet))
        write_json(args.job / "score-plan.json", plan)
        if name == "plan":
            return {
                "edit": str(args.job / "score-plan.json"),
                "status": plan["status"],
                "recordings": plan["distinct_recordings"],
                "issues": plan["issues"],
            }
    if name in ("render", "score"):
        from delivery import render

        return render(args.job, getattr(args, "edit", None) or args.job / "score-plan.json", args.out)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        result = main()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result.get("errors") and not (result.get("analyzed") or result.get("reused")):
            sys.exit(1)
    except (ValueError, RuntimeError, OSError, KeyError) as exc:
        sys.exit(str(exc))
