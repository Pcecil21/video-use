"""Build and search the bounded Ableton audition index in the existing music catalog."""

import argparse
import csv
from contextlib import closing
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import quote

import soundfile as sf
from scipy.io import wavfile

import automix_words
import catalog
import recordings
from library_passages import ROLES, build_drops, clean_lines, measure_bars, speech_levels

VERSION = {"music": "3", "speech": "3"}
ANALYZER = {"music": "ableton-eight-bar-build", "speech": "ableton-complete-line"}
FIELD = {"music": "build_to_vocal_free_drop", "speech": "clean_spoken_line"}
QUESTIONS = {
    "music": "Find an eight-bar build that lands on a vocal-free drop",
    "speech": "Find a clean spoken line under 12 seconds with a complete ending",
}


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def publish(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, delete=False, mode="w", encoding="utf-8", newline=""
    ) as f:
        tmp = Path(f.name)
        try:
            f.write(text)
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def save(path, obj):
    publish(path, json.dumps(obj, ensure_ascii=False, indent=2))


def scope(db, folder, library):
    """Freeze the actual cohort once. Later builds won't enroll newly separated songs."""
    file = folder / "scope.json"
    library = library.resolve()
    if file.is_file():
        pinned = read(file)
        if Path(pinned["library"]) != library:
            raise ValueError(f"This index belongs to {pinned['library']}")
        return pinned
    if not library.is_dir() or not (library / "Voice-Gems").is_dir():
        raise FileNotFoundError(f"Music library or Voice-Gems folder unavailable at {library}")
    with closing(catalog.connect(db)) as c:
        locations = {}
        for rid, path in c.execute("SELECT recording,path FROM locations ORDER BY path"):
            locations.setdefault(rid, []).append(Path(path))
        songs = {}
        groups = {}
        for rid, separator, role, stem in c.execute(
            "SELECT source_recording,separator,stem,stem_recording FROM stems ORDER BY 1,2,3"
        ):
            if role not in ROLES:
                continue
            paths = [
                p
                for p in locations.get(rid, [])
                if library in p.parents
                and p.relative_to(library).parts[0].casefold() not in {"dj-blends", "voice-gems"}
                and p.is_file()
            ]
            media = next((p for p in locations.get(stem, []) if p.is_file()), None)
            if paths and media:
                songs[rid] = str(paths[0])
                groups.setdefault((rid, separator), {})[role] = {"sha": stem, "file": str(media)}
    music = {}
    for (rid, separator), stems in groups.items():
        if set(stems) == set(ROLES) and rid not in music:
            music[rid] = dict(sha=rid, file=songs[rid], separator=separator, stems=stems)
    gems = library / "Voice-Gems"
    clips = sorted(f for f in gems.rglob("*") if f.is_file() and f.suffix.lower() in recordings.AUDIO_EXT)
    speech = [dict(file=str(f), sha=recordings.file_sha256(f)) for f in clips]
    if not music or not speech:
        raise ValueError("No eligible stem sets or Voice-Gems files; the cohort was not saved")
    pinned = dict(
        library=str(library), music=sorted(music.values(), key=lambda r: r["file"].casefold()), speech=speech
    )
    save(file, pinned)
    return pinned


def get_grid(db, rid):
    # Prefer a byte-linked tracker run. Older recordings can have only a score-video tracks row,
    # even though its payload contains beat and downbeat timestamps for exactly these bytes.
    options = []
    for a in catalog.analyses(db, rid):
        if not (a["analyzer"].startswith("beat_this") or a["analyzer"] in {"score-video", "dj-mix"}):
            continue
        data = catalog.load_payload(db, a["id"])
        legacy = "legacy" in a["identity_basis"].lower()
        priority = 0 if not legacy and a["analyzer"].startswith("beat_this") else 2 if legacy else 1
        options.append((priority, f"{a['analyzer']} / {a['version']}", legacy, data))
    with closing(catalog.connect(db)) as c:
        exists = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tracks'").fetchone()
        if exists:
            for version, data in c.execute(
                "SELECT version,data FROM tracks WHERE hash=? ORDER BY version", (rid,)
            ):
                options.append((1, f"score-video / {version}", False, json.loads(data)))
    valid = [
        (priority, -len(p["beats"]), name, legacy, p)
        for priority, name, legacy, p in options
        if len(p.get("beats", [])) >= 2 and len(p.get("downbeats", [])) >= 2
    ]
    if not valid:
        return dict(source="no supported beat grid", beats=[], downbeats=[], confidence=None, legacy=False)
    _, _, src, legacy, out = min(valid, key=lambda v: v[:3])
    return dict(
        source=src,
        beats=out["beats"],
        downbeats=out["downbeats"],
        confidence=out.get("grid_confidence"),
        legacy=legacy,
    )


def restore(db, item):
    return Path(recordings.resolve(db, item["file"], expected=item["sha"])["path"])


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def cached(db, rid, kind, settings):
    for a in catalog.analyses(db, rid):
        if (
            a["analyzer"] == ANALYZER[kind]
            and a["version"] == VERSION[kind]
            and json.loads(a["settings"]) == settings
        ):
            return a["id"]
    return None


def music_index(db, item, path):
    rid = item["sha"]
    grid = get_grid(db, rid)
    settings = dict(
        stems={k: v["sha"] for k, v in item["stems"].items()},
        separator=item["separator"],
        grid_sha256=fingerprint(grid),
    )
    aid = cached(db, rid, "music", settings)
    if aid is None:
        paths = {role: restore(db, item["stems"][role]) for role in ROLES}
        duration = recordings.probe(path)["duration_s"]
        bars = measure_bars(paths, grid, duration)
        hits = build_drops(bars, grid)
        payload = dict(grid_source=grid["source"], duration=duration, bars=bars, build_drops=hits)
        aid = catalog.record_analysis(
            db, rid, ANALYZER["music"], VERSION["music"], settings, payload, str(path)
        )
    else:
        payload = catalog.load_payload(db, aid)
    bars = payload["bars"]
    return dict(
        id=aid,
        file=str(path),
        sha=rid,
        title=path.stem,
        count=len(payload["build_drops"]),
        bars=len(bars),
        first_downbeat=bars[0]["start"] if bars else None,
        grid=payload["grid_source"],
        duration=payload["duration"],
    )


def speech_activity(db, folder, items):
    file = folder / "speech-activity-v1.json"
    spans = read(file) if file.is_file() else {}
    missing = {r["sha"]: str(restore(db, r)) for r in items if r["sha"] not in spans}
    if missing:
        result = subprocess.run(
            [
                str(automix_words.WHISPER_PY),
                str(Path(__file__).with_name("fw_transcribe.py")),
                "--activity-batch",
            ],
            input=json.dumps(missing),
            encoding="utf8",
            stdout=subprocess.PIPE,
            check=True,
        )
        fresh = json.loads(result.stdout)
        if fresh.keys() != missing.keys():
            raise ValueError("Voice activity batch did not cover every requested recording")
        spans.update(fresh)
        save(file, spans)
    return spans


def speech_index(db, item, path, gem, activity):
    rid = item["sha"]
    cache_dir = catalog.store_dir(db).parent / "audition-cache" / "whisper-medium-en-v1" / rid
    transcript_file = automix_words.transcribe_local(path, cache_dir)
    tx = read(transcript_file)
    duration = recordings.probe(path)["duration_s"]
    if abs(tx["audio_duration_secs"] - duration) > 0.18:
        raise ValueError(f"Transcript duration differs from the audition file: {path}")
    ref = gem.get("quote", "")
    with closing(catalog.connect(db)) as c, c:
        c.execute("BEGIN IMMEDIATE")
        sha = catalog._put(db, tx)
        c.execute(
            "INSERT INTO transcripts(recording,engine,language,payload_sha256,identity_basis,source,created) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(source) DO UPDATE SET payload_sha256=excluded.payload_sha256,"
            "engine=excluded.engine, language=excluded.language WHERE recording=excluded.recording",
            (rid, tx["engine"], tx["language"], sha, "content hash", str(transcript_file), recordings._now()),
        )
    settings = dict(
        transcript_sha256=sha, reference_sha256=fingerprint(ref), activity_sha256=fingerprint(activity)
    )
    aid = cached(db, rid, "speech", settings)
    if aid is None:
        levels, step, duration = speech_levels(path)
        lines = clean_lines(tx, ref, duration, levels, step, activity)
        payload = dict(duration=duration, clean_lines=lines, sentences=automix_words.sentences(tx))
        aid = catalog.record_analysis(
            db, rid, ANALYZER["speech"], VERSION["speech"], settings, payload, str(path)
        )
    else:
        payload = catalog.load_payload(db, aid)
    return dict(
        id=aid,
        file=str(path),
        sha=rid,
        title=gem.get("title", path.stem),
        speaker=gem.get("speaker", ""),
        count=len(payload["clean_lines"]),
        sentences=len(payload["sentences"]),
        duration=duration,
    )


def build(db, folder, library, part):
    pinned = scope(db, folder, library)
    for kind in ("music", "speech") if part == "both" else (part,):
        gems = {}
        if kind == "speech":
            gems = {g["name"]: g for g in read(library / "Voice-Gems" / "gems-catalog.json")}
            activity = speech_activity(db, folder, pinned[kind])
        entries = []
        for i, item in enumerate(pinned[kind], 1):
            path = restore(db, item)
            if kind == "music":
                row = music_index(db, item, path)
            else:
                row = speech_index(db, item, path, gems.get(Path(item["file"]).name, {}), activity[item["sha"]])
            stat = path.stat()
            row.update(size=stat.st_size, mtime_ns=stat.st_mtime_ns)
            entries.append(row)
            print(f"{kind} {i}/{len(pinned[kind])}: {row['count']} matches | {path.name}", flush=True)
        # Keep the last complete inventory visible if a drive goes offline or a build is interrupted.
        save(folder / (kind + ".json"), entries)


def query(db, folder, kind):
    entries = read(folder / (kind + ".json"))
    rows = []
    with closing(catalog.connect(db)) as c:
        for entry in entries:
            current = c.execute(
                "SELECT 1 FROM analyses WHERE id=? AND recording=? AND analyzer=? AND version=?",
                (entry["id"], entry["sha"], ANALYZER[kind], VERSION[kind]),
            ).fetchone()
            if not current:
                raise ValueError(f"Index version or catalog mismatch for {entry['file']}; rebuild the index")
            result = c.execute(
                "SELECT claims.value FROM claims JOIN analyses ON analyses.id=claims.analysis "
                "WHERE analysis=? AND claims.recording=? AND field=? AND analyzer=? AND version=?",
                (entry["id"], entry["sha"], FIELD[kind], ANALYZER[kind], VERSION[kind]),
            ).fetchall()
            if len(result) != entry["count"]:
                raise ValueError(f"Index version or catalog mismatch for {entry['file']}; rebuild the index")
            path = Path(entry["file"])
            stat = path.stat() if path.is_file() else None
            if not stat or (stat.st_size, stat.st_mtime_ns) != (entry.get("size"), entry.get("mtime_ns")):
                path = restore(db, entry)
                entry["file"] = str(path)
            for (value,) in result:
                passage = json.loads(value)
                if kind == "speech":
                    passage["text"] = re.sub(r"(?<=\d)\s*,\s*(?=\d{3}\b)", ",", passage["text"])
                rows.append(
                    dict(
                        passage,
                        file=str(path),
                        title=entry["title"],
                        speaker=entry.get("speaker", ""),
                        uri=path.as_uri(),
                    )
                )
    rows.sort(key=lambda r: (r.get("uncertain", False), -r["score"], r["file"], r["start"]))
    return entries, rows


def stamp(s):
    ms = round(s * 1000)
    return f"{ms // 60000}:{ms // 1000 % 60:02}.{ms % 1000:03}"


def export_cue(out, kind, row):
    target = out / ("Music cues" if kind == "music" else "Speech cues")
    target.mkdir(parents=True, exist_ok=True)
    source = Path(row["file"])
    with sf.SoundFile(source) as f:
        rate = f.samplerate
        start, end = (round(row[k] * rate) for k in ("start", "end"))
        if not 0 <= start < end <= len(f):
            raise ValueError(f"Cue outside the decoded audio: {source} {start}-{end}")
        f.seek(start)
        audio = f.read(end - start, dtype="float32", always_2d=True)
    with tempfile.NamedTemporaryFile(dir=target, suffix=".wav", delete=False) as handle:
        tmp = Path(handle.name)
    try:
        if audio.min() < -1 or audio.max() > 1 - 2**-23:
            # MP3 decoding can exceed full scale. A float WAV preserves those peaks and the original gain.
            wavfile.write(tmp, rate, audio)
        else:
            sf.write(tmp, audio, rate, subtype="PCM_24")
        sha = recordings.file_sha256(tmp)
        offset = stamp(row["start"]).replace(":", "m") + "s"
        if kind == "music":
            label = f"{source.stem[:80]} - build bars {row['first_bar']}-{row['last_bar']} into drop {row['drop_bar']}"
            if row["uncertain"]:
                label += " - check downbeat"
            elif row["ordinal_uncertain"]:
                label += " - approx bars"
        else:
            phrase = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", row["reference"])
            phrase = " ".join(phrase.split())
            if len(phrase) > 80:
                phrase = phrase[:81].rsplit(" ", 1)[0]
            label = f"{phrase.rstrip(' .!')} - {source.stem[:65]}"
        cue = target / f"{label} - {offset} - {sha[:8]}.wav"
        if cue.is_file():
            if recordings.file_sha256(cue) != sha:
                raise ValueError(f"Existing cue was edited. Export to a new folder to preserve it: {cue}")
        else:
            os.replace(tmp, cue)
        return cue
    finally:
        tmp.unlink(missing_ok=True)


def report(db, folder, out=None, clips=False):
    out = (out or folder).resolve()
    data = {}
    for kind in ("music", "speech"):
        inventory, rows = query(db, folder, kind)
        if clips:
            for r in rows:
                cue = export_cue(out, kind, r)
                r["cue_file"] = str(cue)
                r["cue_href"] = quote(cue.relative_to(out).as_posix())
        data[kind] = dict(inventory=inventory, rows=rows)
    template = Path(__file__).with_name("library_auditions.html").read_text(encoding="utf8")
    blob = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    publish(out / "Audition index.html", template.replace("__INDEX_DATA__", blob))
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow(
        [
            "search",
            "file",
            "in",
            "drop",
            "out",
            "in_s",
            "drop_s",
            "out_s",
            "build_bars",
            "drop_bar",
            "vocal_free_through_bar",
            "downbeat",
            "source_bar_numbers",
            "phrase_or_build",
            "speech_ending",
            "cue_wav",
        ]
    )
    for kind, group in data.items():
        for r in group["rows"]:
            music = kind == "music"
            writer.writerow(
                [
                    kind,
                    r["file"],
                    stamp(r["start"]),
                    stamp(r["drop"]) if music else "",
                    stamp(r["end"]),
                    r["start"],
                    r.get("drop", ""),
                    r["end"],
                    f"{r['first_bar']}-{r['last_bar']}" if music else "",
                    r.get("drop_bar", ""),
                    r.get("clear_through_bar", ""),
                    ("UNCERTAIN: " if r.get("uncertain") else "") + r.get("downbeat_note", ""),
                    ("approximate" if r.get("ordinal_uncertain") or r.get("uncertain") else "tracked")
                    if music
                    else "",
                    r.get("text") or r["build"],
                    r.get("boundary", ""),
                    r.get("cue_file", ""),
                ]
            )
    publish(out / "Audition cues.csv", "\ufeff" + buf.getvalue())
    print(out / "Audition index.html")


def show_map(db, folder, name):
    matches = [
        (kind, entry)
        for kind in ANALYZER
        for entry in read(folder / (kind + ".json"))
        if name.casefold() in (entry["file"] + " " + entry["title"]).casefold()
    ]
    if len(matches) != 1:
        raise ValueError(
            "Use a more specific file or title. Matches: " + ", ".join(e["title"] for _, e in matches)
        )
    kind, entry = matches[0]
    print(restore(db, entry))
    payload = catalog.load_payload(db, entry["id"])
    if kind == "speech":
        for s in payload["sentences"]:
            print(stamp(s["start"]), stamp(s["end"]), s["text"], sep="\t")
        return
    print("Source-grid bars (estimated); stem levels are dBFS. Times are on the original file.")
    print("bar\tin\tout\tbeats tracked\tdrums\tbass\tother\tvocals\tgrid")
    for b in payload["bars"]:
        print(
            b["bar"],
            stamp(b["start"]),
            stamp(b["end"]),
            b["beats"],
            *(b[k] for k in ROLES),
            "uncertain: interpolated" if b["inferred_meter"] else "tracked estimate",
            sep="\t",
        )
    if not payload["bars"]:
        print("No supported downbeat intervals.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=recordings.default_db())
    parser.add_argument("--index-dir", type=Path, help="Folder for the frozen scope, report, and cue sheet")
    commands = parser.add_subparsers(dest="command", required=True)
    b = commands.add_parser("build")
    b.add_argument("--library", type=Path, default=catalog.LIBRARY)
    b.add_argument("--part", choices=["both", "music", "speech"], default="both")
    q = commands.add_parser("find")
    q.add_argument("search", help="build-drop, clean-line, or either full question")
    q.add_argument("--contains", default="", help="Filter on file, speaker, or spoken text")
    q.add_argument("--limit", type=int, default=None)
    export = commands.add_parser("report")
    export.add_argument("--out", type=Path, help="Destination for the HTML and CSV")
    export.add_argument("--clips", action="store_true", help="Export a WAV cue for each matching source range")
    commands.add_parser("map").add_argument("name", help="Unique file or title substring")
    compare = commands.add_parser("compare", help="Build an editable Live Set and two level-matched previews")
    compare.add_argument("--speech", required=True, help="Words or name identifying one indexed line")
    compare.add_argument(
        "--build-a", required=True, help="Indexed build title, optionally followed by @m:ss.sss"
    )
    compare.add_argument("--build-b", required=True, help="A different indexed build")
    compare.add_argument(
        "--riff", help="Indexed passage supplying the common pickup and two-bar hook (default A)"
    )
    compare.add_argument("--bpm", type=float, default=136, help="Shared session tempo (default 136)")
    compare.add_argument("--out", type=Path, help="New Ableton project directory")
    compare.add_argument(
        "--live-resources", type=Path, help="Live 12 Resources directory if autodetection fails"
    )
    compare.add_argument(
        "--plan-only", action="store_true", help="Print the exact cues and timing without rendering"
    )
    args = parser.parse_args(argv)
    folder = (args.index_dir or args.db.parent / "ableton-index").resolve()
    if args.command == "build":
        build(args.db, folder, args.library.resolve(), args.part)
        if args.part == "both":
            report(args.db, folder)
    elif args.command == "report":
        report(args.db, folder, args.out, args.clips)
    elif args.command == "map":
        show_map(args.db, folder, args.name)
    elif args.command == "compare":
        import audition_compare

        try:
            audition_compare.run(args.db, folder, args)
        except (ValueError, OSError, recordings.Unresolved) as e:
            parser.exit(1, f"compare: {e}\n")
    else:
        aliases = {v.lower(): k for k, v in QUESTIONS.items()}
        aliases.update({"build-drop": "music", "clean-line": "speech"})
        key = args.search.strip().rstrip("?.").casefold()
        if key not in aliases:
            parser.error("choose build-drop or clean-line")
        if args.limit is not None and args.limit < 1:
            parser.error("--limit must be positive")
        _, rows = query(args.db, folder, aliases[key])
        hits = [
            r
            for r in rows
            if args.contains.casefold()
            in " ".join(
                (r["file"], r["title"], r["speaker"], r.get("text", ""), r.get("reference", ""))
            ).casefold()
        ]
        print(f"{len(hits)} {'match' if len(hits) == 1 else 'matches'}")
        for r in hits[: args.limit]:
            print(r["file"], f"  {stamp(r['start'])} - {stamp(r['end'])}", sep="\n")
            if "drop" in r:
                print(
                    f"  Build bars {r['first_bar']}-{r['last_bar']}. Drop {stamp(r['drop'])} "
                    f"(bar {r['drop_bar']}). {'UNCERTAIN: ' if r['uncertain'] else ''}{r['downbeat_note']}"
                )
                if r["ordinal_uncertain"]:
                    print("  Approximate source bar numbers: the earlier grid is irregular.")
            else:
                print(f"  {r['text']} ({r['boundary']})")
                if r["match"] < 1:
                    print(f"  Clip notes give “{r['reference']}”")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    main()
