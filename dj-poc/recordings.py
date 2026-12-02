"""Recording identity: a recording is its content (SHA-256), wherever the file happens to live.

Why this exists: the music catalog and 23 saved specs pointed at C:\\Users\\pceci\\Music after the library moved
to D:\\Music. Nothing mapped an old path to the same audio, so old jobs could not be re-rendered and the catalog's
84 analyses were unreachable. Matching by file name would be a guess (two different recordings can share a name),
so paths are resolved only through content that was actually hashed.

Storage: two tables added to the existing score-video catalog (library.sqlite3), next to its `tracks`, `vectors`
and `paths` tables, so there is still one music catalog:

  recordings  one row per distinct content: kind (original / generated), why that kind was assigned, parent
              recording when derived, the folder that produced it (a DJ-Blends export -> its render run), format
              and audio properties.
  locations   every path a recording has been seen at. A path that disappears is kept with `missing_since` set;
              it is history, and it is what lets an old spec find the file's new home.

Usage (DJ env python):
  python recordings.py import-legacy                 # old catalog paths -> history
  python recordings.py scan D:/Music --generated D:/Music/DJ-Blends
  python recordings.py scan D:/Videos/DJ-Blend-PoC-from-C-20261130 --kind derived   # production archive
  python recordings.py link-renders C:/Users/pceci/Videos/DJ-Blend-PoC D:/Videos/DJ-Blend-PoC
  python recordings.py resolve "C:/Users/pceci/Music/Some Song.mp3"
  python recordings.py resolve-specs C:/Users/pceci/Videos/DJ-Blend-PoC   # writes spec.resolved.json copies
  python recordings.py repair-catalog D:/Music       # score-video reuses its analyses at the new root
  python recordings.py status
"""
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
import unicodedata
from contextlib import closing
from pathlib import Path

AUDIO_EXT = {".aif", ".aiff", ".flac", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".wma"}


def default_db():
    """The score-video catalog, unless DJ_LIBRARY_DB points elsewhere (tests, other machines)."""
    env = os.environ.get("DJ_LIBRARY_DB")
    if env:
        return Path(env)
    return Path(os.environ.get("LOCALAPPDATA", Path.home() / ".cache")) / "score-video" / "library.sqlite3"


class Unresolved(LookupError):
    """A path could not be tied to verified content. The message says why; nothing was substituted."""


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def norm(path):
    """Comparable form of a path: same Unicode form, separators and (on Windows) case.
    Old specs spell the same file as C:/Users/... and C:\\Users\\...; both must find the same row."""
    return os.path.normcase(os.path.normpath(unicodedata.normalize("NFC", str(path))))


# Hashing a 10 MB song takes ~30 ms, but specs reference 100 MB stems many times; remember within one process.
_HASHES = {}


def file_sha256(path, fresh=False):
    """SHA-256 of a file. `fresh=True` re-reads the bytes even on a cache hit: a same-size rewrite inside one
    timestamp tick keeps path, size, mtime and inode, so a check that must see the current bytes asks for it."""
    p = Path(path)
    st = p.stat()
    key = (norm(p), st.st_size, st.st_mtime_ns, st.st_ino)       # st_ino: a replaced file is a new file
    if fresh or key not in _HASHES:
        with p.open("rb") as f:
            _HASHES[key] = hashlib.file_digest(f, "sha256").hexdigest()
    return _HASHES[key]


def probe(path):
    """Format and audio properties from ffprobe. Unknown values stay None rather than failing the scan."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                              "format=format_name,duration:stream=codec_name,sample_rate,channels", "-of", "json", str(path)],
                             capture_output=True, text=True, timeout=60)
        d = json.loads(out.stdout or "{}")
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        d = {}
    s = (d.get("streams") or [{}])[0]
    f = d.get("format") or {}
    num = lambda v, t: t(v) if v not in (None, "N/A") else None
    return {"format": f.get("format_name"), "codec": s.get("codec_name"), "sample_rate": num(s.get("sample_rate"), int),
            "channels": num(s.get("channels"), int), "duration_s": num(f.get("duration"), float)}


def connect(db=None):
    db = Path(db or default_db())
    db.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(db, timeout=60)
    c.executescript("""
        CREATE TABLE IF NOT EXISTS recordings(
          id TEXT PRIMARY KEY,            -- SHA-256 of the file's bytes
          kind TEXT NOT NULL,             -- original | generated | derived | unclassified
          kind_basis TEXT,                -- why: folder rule, legacy catalog, linked by identical bytes ...
          parent TEXT,                    -- recording this one was derived from (e.g. a stem's source), when known
          produced_by TEXT,               -- folder that produced it (render run), for generated audio
          size INTEGER, format TEXT, codec TEXT, sample_rate INTEGER, channels INTEGER, duration_s REAL,
          first_seen TEXT);
        CREATE TABLE IF NOT EXISTS locations(
          path TEXT PRIMARY KEY, norm TEXT NOT NULL, recording TEXT NOT NULL,
          size INTEGER, mtime_ns INTEGER,
          first_seen TEXT, last_verified TEXT,
          missing_since TEXT);            -- NULL = the file was there when last checked
        CREATE INDEX IF NOT EXISTS locations_norm ON locations(norm);
        CREATE INDEX IF NOT EXISTS locations_recording ON locations(recording);
    """)
    return c


def _ensure_recording(c, sha, path, kind, basis, size):
    """Create the recording row if new; fill in audio properties if they were never read."""
    row = c.execute("SELECT kind, sample_rate FROM recordings WHERE id=?", (sha,)).fetchone()
    if row is None:
        c.execute("INSERT INTO recordings(id, kind, kind_basis, size, first_seen) VALUES (?,?,?,?,?)", (sha, kind, basis, size, _now()))
        row = (kind, None)
    elif (kind == "generated" and row[0] != "generated") or (row[0] == "unclassified" and kind != "unclassified"):
        # The explicit generated-folder rule relabels, and a scan with a class replaces 'unclassified' (a song a
        # draft or spec saw before the library scan). Seeing a library original inside the archive or at a spec's
        # path does not make it derived or unclassified.
        c.execute("UPDATE recordings SET kind=?, kind_basis=? WHERE id=?", (kind, basis, sha))
    if row[1] is None:
        p = probe(path)
        c.execute("UPDATE recordings SET size=?, format=?, codec=?, sample_rate=?, channels=?, duration_s=? WHERE id=?",
                  (size, p["format"], p["codec"], p["sample_rate"], p["channels"], p["duration_s"], sha))


def _put_location(c, path, sha, st):
    c.execute("""INSERT INTO locations(path, norm, recording, size, mtime_ns, first_seen, last_verified, missing_since)
                 VALUES (?,?,?,?,?,?,?,NULL)
                 ON CONFLICT(path) DO UPDATE SET recording=excluded.recording, size=excluded.size,
                   mtime_ns=excluded.mtime_ns, last_verified=excluded.last_verified, missing_since=NULL""",
              (str(path), norm(path), sha, st.st_size, st.st_mtime_ns, _now(), _now()))


def _under(path, roots):
    n = norm(path)
    return any(n == norm(r) or n.startswith(norm(r) + os.sep) for r in roots)


def scan(db, root, generated=(), kind="original"):
    """Register every audio file under `root`. Files under a `generated` folder are recordings we produced
    (e.g. DJ-Blends exports), so they are not offered as ordinary sources. `kind="derived"` registers a
    production archive (stems, renders, previews): made by our processing, never library sources. A file whose size and mtime match
    its last verification is not re-hashed. Locations under `root` that are gone get `missing_since`."""
    root = Path(root)
    report = {"files": 0, "hashed": 0, "reused": 0, "new_recordings": 0, "missing": 0}
    ids, seen = set(), set()
    with closing(connect(db)) as c, c:
        for p in sorted(root.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in AUDIO_EXT:
                continue
            st = p.stat()
            report["files"] += 1
            seen.add(str(p))
            row = c.execute("SELECT recording FROM locations WHERE path=? AND size=? AND mtime_ns=? AND missing_since IS NULL",
                            (str(p), st.st_size, st.st_mtime_ns)).fetchone()
            if row:
                sha = row[0]; report["reused"] += 1
            else:
                sha = file_sha256(p); report["hashed"] += 1
            new = c.execute("SELECT 1 FROM recordings WHERE id=?", (sha,)).fetchone() is None
            report["new_recordings"] += new
            gen = _under(p, generated)
            k = "generated" if gen else kind
            _ensure_recording(c, sha, p, k, "folder rule: generated" if gen else f"scan of {root} as {kind}", st.st_size)
            _put_location(c, p, sha, st)
            ids.add(sha)
        for (path,) in c.execute("SELECT path FROM locations WHERE missing_since IS NULL").fetchall():
            if path not in seen and _under(path, [root]) and not Path(path).exists():
                c.execute("UPDATE locations SET missing_since=? WHERE path=?", (_now(), path))
                report["missing"] += 1
    report["recordings"] = len(ids)
    return report


def import_legacy(db, source_db=None):
    """Copy the score-video catalog's `paths` rows (path -> hash) into location history. Those rows are the only
    record of where each analysed recording used to live; keeping them lets old specs resolve by content."""
    n = 0
    with closing(connect(db)) as c, c:
        src = c if source_db is None else sqlite3.connect(source_db)
        rows = src.execute("SELECT path, hash, size, mtime FROM paths").fetchall()
        for path, sha, size, mtime in rows:
            if c.execute("SELECT 1 FROM locations WHERE path=?", (path,)).fetchone():
                continue
            c.execute("INSERT OR IGNORE INTO recordings(id, kind, kind_basis, size, first_seen) VALUES (?,?,?,?,?)",
                      (sha, "original", "legacy catalog", size, _now()))
            gone = None if Path(path).exists() else _now()
            c.execute("INSERT INTO locations(path, norm, recording, size, mtime_ns, first_seen, last_verified, missing_since) "
                      "VALUES (?,?,?,?,?,?,NULL,?)", (path, norm(path), sha, size, mtime, _now(), gone))
            n += 1
    return n


def _verified(c, path, sha):
    """True when the file at `path` still has content `sha` (re-hashed only if size or mtime changed)."""
    p = Path(path)
    if not p.is_file():
        c.execute("UPDATE locations SET missing_since=COALESCE(missing_since, ?) WHERE path=?", (_now(), str(path)))
        return False
    st = p.stat()
    row = c.execute("SELECT size, mtime_ns FROM locations WHERE path=?", (str(path),)).fetchone()
    if row != (st.st_size, st.st_mtime_ns) and file_sha256(p) != sha:
        return False
    return True


def resolve(db, ref, expected=None):
    """Find the current file for a path written in an old spec.

    Returns {"path", "recording", "how"}: how = "at path" (the file is still there) or "relocated" (found by the
    recording that was last seen at `ref`). `expected` is a SHA-256 the caller requires (new specs carry one).
    Raises Unresolved instead of guessing: never matches by name."""
    p = Path(ref)
    with closing(connect(db)) as c, c:
        if p.is_file():
            sha = file_sha256(p)
            if expected and sha != expected:
                raise Unresolved(f"{ref}: the file there now is a different recording ({sha[:12]}) than expected ({expected[:12]})")
            # A verified observation: remember it, so this path can be followed if the file moves later.
            _ensure_recording(c, sha, p, "unclassified", "seen at a path a spec uses", p.stat().st_size)
            _put_location(c, p, sha, p.stat())
            return {"path": str(p), "recording": sha, "how": "at path"}
        rows = c.execute("SELECT DISTINCT recording FROM locations WHERE norm=?", (norm(ref),)).fetchall()
        if not rows and expected:
            rows = [(expected,)]        # the caller knows the content (from an earlier verified resolution)
        if not rows:
            raise Unresolved(f"{ref}: missing, and no recording was ever registered at this path")
        if len(rows) > 1 and not expected:
            raise Unresolved(f"{ref}: more than one recording has been seen at this path; the spec must name the hash")
        sha = expected or rows[0][0]
        if (sha,) not in rows:
            raise Unresolved(f"{ref}: the expected recording {sha[:12]} was never seen at this path")
        for (path,) in c.execute("SELECT path FROM locations WHERE recording=? AND missing_since IS NULL ORDER BY path", (sha,)).fetchall():
            if _verified(c, path, sha):
                return {"path": path, "recording": sha, "how": "relocated"}
        raise Unresolved(f"{ref}: recording {sha[:12]} is known, but no current copy of it was found")


def _audio_refs(value):
    if isinstance(value, dict):
        for v in value.values():
            yield from _audio_refs(v)
    elif isinstance(value, list):
        for v in value:
            yield from _audio_refs(v)
    elif isinstance(value, str) and Path(value).suffix.lower() in AUDIO_EXT and os.path.isabs(value):
        yield value


def _replace(value, mapping):
    if isinstance(value, dict):
        return {k: _replace(v, mapping) for k, v in value.items()}
    if isinstance(value, list):
        return [_replace(v, mapping) for v in value]
    return mapping.get(value, value) if isinstance(value, str) else value


def resolve_spec_file(db, spec_path):
    """Write `<name>.resolved.json` beside a spec, with every audio path mapped through recording identity and a
    `source_identity` block recording what each path resolved to. The original spec is never modified.
    Unresolved paths are left as they were and listed in `source_unresolved`."""
    spec_path = Path(spec_path)
    spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    target = spec_path.with_name(spec_path.stem + ".resolved.json")
    # Hashes an earlier resolution verified for these exact paths. They let a moved job folder be found again,
    # and they make sure it is the same audio that is found.
    known = {}
    if target.is_file():
        earlier = json.loads(target.read_text(encoding="utf-8"))
        known = {ref: v["recording"] for ref, v in earlier.get("source_identity", {}).items()}
    identity, unresolved = {}, {}
    for ref in dict.fromkeys(_audio_refs(spec)):
        try:
            identity[ref] = resolve(db, ref, expected=known.get(ref))
        except Unresolved as e:
            unresolved[ref] = str(e)
    out = _replace(spec, {k: v["path"] for k, v in identity.items()})
    out["source_identity"] = identity
    out["source_unresolved"] = unresolved
    out["resolved_from"] = {"spec": str(spec_path), "sha256": hashlib.sha256(spec_path.read_bytes()).hexdigest(), "at": _now()}
    target.write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    return {"spec": str(spec_path), "resolved": len(identity), "relocated": sum(v["how"] == "relocated" for v in identity.values()),
            "unresolved": list(unresolved), "written": str(target)}


def link_renders(db, archive_roots):
    """Link generated exports (e.g. DJ-Blends) to the archive render they were copied from. Identical bytes mean
    the archive file is another location of the same recording; `produced_by` records the folder that made it
    (normally a run folder holding spec.json and provenance). Only same-size files are hashed, so walking the
    21 GB archive is cheap. Re-encoded or renamed-and-edited exports stay unlinked: produced_by unknown."""
    linked = 0
    with closing(connect(db)) as c, c:
        want = {}
        for sha, size in c.execute("SELECT id, size FROM recordings WHERE kind='generated' AND produced_by IS NULL"):
            want.setdefault(size, set()).add(sha)
        for root in archive_roots:
            for p in sorted(Path(root).rglob("*")):
                if not want:
                    break
                if p.suffix.lower() not in AUDIO_EXT or not p.is_file():
                    continue
                st = p.stat()
                if st.st_size not in want or file_sha256(p) not in want[st.st_size]:
                    continue
                sha = file_sha256(p)
                c.execute("UPDATE recordings SET produced_by=? WHERE id=?", (str(p.parent), sha))
                _put_location(c, p, sha, st)
                want[st.st_size].discard(sha)
                if not want[st.st_size]:
                    del want[st.st_size]
                linked += 1
    return linked


def repair_catalog(db, root):
    """Point score-video's `paths` table at the current library root for every original recording it has
    already analysed, so its 84 analyses and CLAP vectors are used again without re-analysis. Generated audio
    (DJ-Blends) is left out of source retrieval on purpose. Recordings with no analysis are listed, not analysed:
    that takes score-video's indexer and CPU time."""
    root = Path(root).resolve()
    report = {"reused": 0, "generated_skipped": 0, "needs_analysis": []}
    with closing(connect(db)) as c, c:
        rows = c.execute("""SELECT l.path, l.recording, l.size, l.mtime_ns, r.kind FROM locations l
                            JOIN recordings r ON r.id = l.recording WHERE l.missing_since IS NULL ORDER BY l.path""").fetchall()
        for path, sha, size, mtime, kind in rows:
            if not _under(path, [root]):
                continue
            if kind != "original":
                report["generated_skipped"] += 1
                continue
            versions = [v for (v,) in c.execute("SELECT version FROM tracks WHERE hash=?", (sha,))]
            if not versions:
                report["needs_analysis"].append(path)
                continue
            for v in versions:
                c.execute("INSERT OR REPLACE INTO paths(root, path, size, mtime, hash, version) VALUES (?,?,?,?,?,?)",
                          (str(root), path, size, mtime, sha, v))
            report["reused"] += 1
    return report


def status(db):
    with closing(connect(db)) as c:
        kinds = dict(c.execute("SELECT kind, COUNT(*) FROM recordings GROUP BY kind"))
        live = c.execute("SELECT COUNT(*) FROM locations WHERE missing_since IS NULL").fetchone()[0]
        gone = c.execute("SELECT COUNT(*) FROM locations WHERE missing_since IS NOT NULL").fetchone()[0]
        orphan = c.execute("SELECT COUNT(*) FROM recordings r WHERE NOT EXISTS "
                           "(SELECT 1 FROM locations l WHERE l.recording=r.id AND l.missing_since IS NULL)").fetchone()[0]
    return {"recordings_by_kind": kinds, "live_locations": live, "historical_locations": gone, "recordings_without_a_current_file": orphan}


def main(argv):
    sys.stdout.reconfigure(errors="replace")
    if not argv:
        print(__doc__); return 2
    cmd, args = argv[0], argv[1:]
    db = default_db()
    if cmd == "import-legacy":
        print("imported", import_legacy(db), "legacy catalog paths")
    elif cmd == "scan":
        opts = ("--generated", "--kind")
        gen = [args[i + 1] for i, a in enumerate(args) if a == "--generated"]
        kind = next((args[i + 1] for i, a in enumerate(args) if a == "--kind"), "original")
        roots = [a for i, a in enumerate(args) if a not in opts and (i == 0 or args[i - 1] not in opts)]
        for r in roots:
            print(r, scan(db, r, generated=gen, kind=kind))
    elif cmd == "link-renders":
        print("linked", link_renders(db, args), "generated exports to archive renders")
    elif cmd == "resolve":
        for a in args:
            try:
                print(json.dumps(resolve(db, a)))
            except Unresolved as e:
                print("UNRESOLVED:", e)
    elif cmd == "resolve-specs":
        total = {"specs": 0, "refs": 0, "relocated": 0, "unresolved": 0}
        for root in args:
            for s in sorted(Path(root).rglob("spec*.json")):
                if s.name.endswith(".resolved.json"):
                    continue
                r = resolve_spec_file(db, s)
                total["specs"] += 1; total["refs"] += r["resolved"] + len(r["unresolved"])
                total["relocated"] += r["relocated"]; total["unresolved"] += len(r["unresolved"])
                for u in r["unresolved"]:
                    print("UNRESOLVED", s, "->", u)
        print(total)
    elif cmd == "repair-catalog":
        for r in args:
            print(r, json.dumps(repair_catalog(db, r), indent=1))
    elif cmd == "status":
        print(json.dumps(status(db), indent=1))
    else:
        print(__doc__); return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
