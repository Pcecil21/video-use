"""What is known about each recording: analyses, claims, stems, transcripts and pairing history.

Why this exists: before 2026-12-01 analysis results lived in four unconnected places (job `draft/` JSON caches,
the dj-mix cache database, score-video's `tracks` table, transcripts named by file stem in job folders). Each new
job analysed again because nothing found the earlier result, folder moves broke path-keyed files, and a key or
meter guess was stored as a bare value indistinguishable from a measurement.

Storage: tables in the score-video catalog (library.sqlite3), beside `recordings` (recordings.py) and
`feedback` (feedback.py), so there is still one catalog:

  analyses           one run of one analyzer on one recording: analyzer, version, settings, where its full
                     payload is (a content-addressed store file, or score-video's own `tracks` row), how the
                     recording was identified, where it was imported from.
  claims             small queryable values and spans taken from an analysis or added by a person: key, BPM,
                     meter, sections, chords, transcript lines. Every claim has a kind:
                       measured          computed from the samples (duration, loudness, peak)
                       model_estimate    a model or heuristic's reading (key, tempo, beats, meter, sections, words)
                       human_annotation  something Pete or another person stated
                       agent_hypothesis  an agent's interpretation
  stems              which stem files were separated from which recording, by which separator.
  transcripts        a transcript's payload, engine and how its audio was identified.
  candidates         pairings proposed for a brief, with their passages and reason (candidate_members).

Arrays (beats, chroma, word lists) stay in the store, `<catalog folder>/store/<aa>/<sha256>.json`, and are
checked against their hash when read. Listening approval is not here: it lives in feedback.py.

Usage (DJ env python):
  python catalog.py import D:/Videos/DJ-Blend-PoC-from-C-20261130 D:/Videos/DJ-Blend-PoC   # caches, stems, transcripts
  python catalog.py import-djmix [%LOCALAPPDATA%/dj-mix/cache/analysis.sqlite3]
  python catalog.py import-stems %LOCALAPPDATA%/dj-mix/cache/stems
  python catalog.py link-scorevideo
  python catalog.py show "D:/Music/Zach Bryan - Nine Ball.mp3"
  python catalog.py annotate <file> <field> <value> --author Pete [--start s --end s] [--note "..."]
  python catalog.py list --kind original
  python catalog.py status
"""
import glob
import hashlib
import json
import os
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import automix_words
import feedback as fb
import recordings as rec

KINDS = ("human_annotation", "measured", "model_estimate", "agent_hypothesis")   # also the display order
# Values computed directly from the samples. Everything else an analyzer reports is a reading of the music
# (tempo, beats, key, chords, meter, sections), so an unlisted field is a model estimate and can never become a
# fact by accident.
MEASURED = {"duration", "lufs", "true_peak_dbtp", "sample_rate", "channels", "frames",
            "stem_to_source_db", "reconstruction_error_db"}
# Where each estimate's confidence comes from in the analyzers' output.
CONFIDENCE = {"key": ("key_confidence", "margin"), "bpm": ("grid_confidence",), "meter": ("grid_confidence",)}
# Bookkeeping and confidence fields: not claims about the music.
NOT_CLAIMS = {"file", "path", "source", "source_sha256", "sha256", "analyzer", "tracker", "target_period",
              "key_confidence", "grid_confidence", "margin", "tonic", "mode", "runner_up", "tempo_note"}
LIBRARY = Path(os.environ.get("DJ_MUSIC_LIBRARY", "D:/Music"))


class NotRegistered(LookupError):
    """The recording is not in the catalog. Register it (recordings.py scan) rather than guess its identity."""


class StoreCorrupt(ValueError):
    """A store file no longer matches the hash its analysis recorded."""


_now = rec._now


def _settings_sha(settings):
    return hashlib.sha256(json.dumps(settings or {}, sort_keys=True).encode()).hexdigest()


def connect(db=None):
    c = fb.connect(db)                       # recordings, locations, renders, feedback
    c.executescript("""
        CREATE TABLE IF NOT EXISTS analyses(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          recording TEXT NOT NULL, analyzer TEXT NOT NULL, version TEXT NOT NULL,
          settings TEXT NOT NULL, settings_sha TEXT NOT NULL,
          payload_sha256 TEXT,            -- store file holding the full payload
          payload_ref TEXT,               -- or a row elsewhere in this catalog ('tracks:<version>')
          identity_basis TEXT NOT NULL,   -- how the recording was identified: content hash, legacy name/size cache ...
          source TEXT, created TEXT,
          UNIQUE(recording, analyzer, version, settings_sha));
        CREATE TABLE IF NOT EXISTS claims(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          recording TEXT NOT NULL, analysis INTEGER,   -- NULL for a person's annotation
          field TEXT NOT NULL, value TEXT, kind TEXT NOT NULL, confidence REAL,
          start_s REAL, end_s REAL,                    -- span on the recording's own clock, when the claim has one
          author TEXT, note TEXT, created TEXT);
        CREATE INDEX IF NOT EXISTS claims_recording ON claims(recording, field);
        CREATE TABLE IF NOT EXISTS stems(
          source_recording TEXT NOT NULL, separator TEXT NOT NULL, stem TEXT NOT NULL,
          stem_recording TEXT NOT NULL, receipt TEXT, created TEXT,
          PRIMARY KEY(source_recording, separator, stem));
        CREATE TABLE IF NOT EXISTS transcripts(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          recording TEXT NOT NULL, engine TEXT, language TEXT, payload_sha256 TEXT NOT NULL,
          identity_basis TEXT NOT NULL, source TEXT UNIQUE, created TEXT);
        CREATE TABLE IF NOT EXISTS candidates(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          brief TEXT, reason TEXT, proposer TEXT, status TEXT NOT NULL, render_artifact TEXT, created TEXT);
        CREATE TABLE IF NOT EXISTS candidate_members(
          candidate INTEGER NOT NULL, recording TEXT NOT NULL, role TEXT NOT NULL, start_s REAL, end_s REAL);
    """)
    return c


def _rows(cur):
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


# ---------------------------------------------------------------- content-addressed store
def store_dir(db=None):
    return Path(db or rec.default_db()).parent / "store"


def _put(db, obj):
    data = json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")
    sha = hashlib.sha256(data).hexdigest()
    f = store_dir(db) / sha[:2] / f"{sha}.json"
    if not f.is_file():
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".partial")
        tmp.write_bytes(data)
        os.replace(tmp, f)
    return sha


def _get(db, sha):
    f = store_dir(db) / sha[:2] / f"{sha}.json"
    data = f.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha:
        raise StoreCorrupt(f"{f} no longer matches its recorded hash; re-import its source")
    return json.loads(data)


# ---------------------------------------------------------------- identity
def _rid(x):
    """A recording id from a 64-hex id or a file (hashed, never looked up by name)."""
    return x if isinstance(x, str) and re.fullmatch(r"[0-9a-f]{64}", x) else rec.file_sha256(x)


def _require(c, rid):
    row = c.execute("SELECT kind FROM recordings WHERE id=?", (rid,)).fetchone()
    if row is None:
        raise NotRegistered(f"recording {rid[:12]} is not in the catalog")
    return row[0]


def register_file(db, path, basis):
    """Register a file whose bytes were just read (e.g. by automix draft). A new recording stays 'unclassified'
    until a library scan says whether it is an original; a known one keeps its kind. Returns its id."""
    p = Path(path)
    sha = rec.file_sha256(p)
    with closing(connect(db)) as c, c:
        rec._ensure_recording(c, sha, p, "unclassified", basis, p.stat().st_size)
        rec._put_location(c, p, sha, p.stat())
    return sha


def _register_derived(c, path, sha, parent, basis):
    """Register a file this pipeline produced (a stem) as a derived recording of `parent`."""
    p = Path(path)
    rec._ensure_recording(c, sha, p, "derived", basis, p.stat().st_size)
    rec._put_location(c, p, sha, p.stat())
    c.execute("UPDATE recordings SET parent=? WHERE id=? AND parent IS NULL", (parent, sha))


# ---------------------------------------------------------------- claims from a payload
def _spans(field, items, duration):
    """Time-span claims from the list shapes analyzers report. Returns (field, value, confidence, start, end)."""
    out = []
    if field == "sections":
        for i, s in enumerate(items):
            if isinstance(s, dict) and "time" in s:              # dj-mix: section starts with labels
                nxt = items[i + 1]["time"] if i + 1 < len(items) else duration
                out.append(("section", s.get("label"), None, s["time"], nxt))
            elif isinstance(s, (int, float)):                     # score-video: boundary times
                nxt = items[i + 1] if i + 1 < len(items) else duration
                out.append(("section", f"section {i + 1}", None, s, nxt))
    elif field == "chord_windows":
        out = [("chord", w.get("chord"), w.get("confidence"), w["start"], w["end"]) for w in items if isinstance(w, dict)]
    elif field == "windows":                                       # score-video: key per 10 s window
        out = [("harmonic_window", w.get("key"), w.get("margin"), w["start"], w["end"]) for w in items
               if isinstance(w, dict) and w.get("key")]
    elif field in ("build_drops", "clean_lines"):
        # Preserve the edit points and evidence together on the source recording's clock.
        name = "build_to_vocal_free_drop" if field == "build_drops" else "clean_spoken_line"
        out = [(name, w, None, w["start"], w["end"]) for w in items]
    return out


def _claims_from(payload):
    duration = payload.get("duration") if isinstance(payload.get("duration"), (int, float)) else None
    out = []
    for k, v in payload.items():
        if k in NOT_CLAIMS:
            continue
        if isinstance(v, (str, int, float, bool)) and v is not None:
            conf = next((payload[c] for c in CONFIDENCE.get(k, ()) if isinstance(payload.get(c), (int, float))), None)
            out.append((k, v, "measured" if k in MEASURED else "model_estimate", conf, None, None))
        elif isinstance(v, list):
            out += [(f, val, "model_estimate", conf, s, e) for f, val, conf, s, e in _spans(k, v, duration)]
    return out


def _insert_claims(c, rid, analysis, claims):
    c.executemany("INSERT INTO claims(recording, analysis, field, value, kind, confidence, start_s, end_s, created) "
                  "VALUES (?,?,?,?,?,?,?,?,?)",
                  [(rid, analysis, f, json.dumps(v), kind, conf, s, e, _now()) for f, v, kind, conf, s, e in claims])


# ---------------------------------------------------------------- record and read
def record_analysis(db, recording, analyzer, version, settings, payload, source, identity_basis="content hash",
                    payload_ref=None):
    """Store one analysis (once per recording, analyzer, version and settings) and the claims it implies.
    Returns the analysis id. `payload_ref` names a row that already holds the payload (score-video tracks);
    otherwise the payload goes to the store."""
    rid = _rid(recording)
    settings_json, settings_sha = json.dumps(settings or {}, sort_keys=True), _settings_sha(settings)
    with closing(connect(db)) as c, c:
        c.execute("BEGIN IMMEDIATE")
        _require(c, rid)
        row = c.execute("SELECT id FROM analyses WHERE recording=? AND analyzer=? AND version=? AND settings_sha=?",
                        (rid, analyzer, version, settings_sha)).fetchone()
        if row:
            return row[0]
        psha = None if payload_ref else _put(db, payload)
        cur = c.execute("INSERT INTO analyses(recording, analyzer, version, settings, settings_sha, payload_sha256, payload_ref, "
                        "identity_basis, source, created) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (rid, analyzer, version, settings_json, settings_sha, psha, payload_ref, identity_basis, source, _now()))
        _insert_claims(c, rid, cur.lastrowid, _claims_from(payload))
        return cur.lastrowid


def analysis_present(db, recording, analyzer, version, settings):
    with closing(connect(db)) as c:
        return c.execute("SELECT 1 FROM analyses WHERE recording=? AND analyzer=? AND version=? AND settings_sha=?",
                         (_rid(recording), analyzer, version, _settings_sha(settings))).fetchone() is not None


def load_payload(db, analysis_id):
    with closing(connect(db)) as c:
        rid, psha, ref = c.execute("SELECT recording, payload_sha256, payload_ref FROM analyses WHERE id=?", (analysis_id,)).fetchone()
        if ref and ref.startswith("tracks:"):
            return json.loads(c.execute("SELECT data FROM tracks WHERE hash=? AND version=?", (rid, ref[7:])).fetchone()[0])
    return _get(db, psha)


def analyses(db, recording):
    with closing(connect(db)) as c:
        return _rows(c.execute("SELECT * FROM analyses WHERE recording=? ORDER BY id", (_rid(recording),)))


def claims(db, recording, field=None):
    """Claims about a recording: human annotations first, then measurements, estimates, hypotheses."""
    order = "CASE kind " + " ".join(f"WHEN '{k}' THEN {i}" for i, k in enumerate(KINDS)) + " END"
    with closing(connect(db)) as c:
        rows = _rows(c.execute(f"SELECT * FROM claims WHERE recording=?{' AND field=?' if field else ''} ORDER BY {order}, id",
                               (_rid(recording), field) if field else (_rid(recording),)))
    for r in rows:
        r["value"] = json.loads(r["value"]) if r["value"] is not None else None
    return rows


def annotate(db, recording, field, value, author, note=None, start_s=None, end_s=None, kind="human_annotation"):
    """Add a person's statement (or an agent's hypothesis) about a recording. Estimates are never overwritten."""
    if kind not in ("human_annotation", "agent_hypothesis"):
        raise ValueError("annotate records human_annotation or agent_hypothesis; analyzers record the rest")
    rid = _rid(recording)
    with closing(connect(db)) as c, c:
        _require(c, rid)
        return c.execute("INSERT INTO claims(recording, analysis, field, value, kind, start_s, end_s, author, note, created) "
                         "VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (rid, None, field, json.dumps(value), kind, start_s, end_s, author, note, _now())).lastrowid


def stems_of(db, recording):
    with closing(connect(db)) as c:
        return _rows(c.execute("SELECT separator, stem, stem_recording, receipt FROM stems WHERE source_recording=? ORDER BY separator, stem",
                               (_rid(recording),)))


def transcripts_of(db, recording):
    with closing(connect(db)) as c:
        return _rows(c.execute("SELECT id, engine, language, identity_basis, source FROM transcripts WHERE recording=?", (_rid(recording),)))


def list_recordings(db, kind):
    """Recordings of one kind that have a current file, with one path each."""
    with closing(connect(db)) as c:
        return _rows(c.execute("SELECT r.id, MIN(l.path) AS path FROM recordings r JOIN locations l ON l.recording=r.id "
                               "WHERE r.kind=? AND l.missing_since IS NULL GROUP BY r.id ORDER BY path", (kind,)))


# ---------------------------------------------------------------- candidates and history
def record_candidate(db, brief, members, reason=None, proposer=None, status="proposed"):
    """A proposed pairing: members = [(file or id, role, passage start s, passage end s)]."""
    with closing(connect(db)) as c, c:
        rows = [(_rid(m[0]), m[1], m[2] if len(m) > 2 else None, m[3] if len(m) > 3 else None) for m in members]
        for r in rows:
            _require(c, r[0])
        cid = c.execute("INSERT INTO candidates(brief, reason, proposer, status, created) VALUES (?,?,?,?,?)",
                        (brief, reason, proposer, status, _now())).lastrowid
        c.executemany("INSERT INTO candidate_members VALUES (?,?,?,?,?)", [(cid, *r) for r in rows])
        return cid


def pairing_history(db, recording):
    """Every proposal and every render that used this recording, with the latest listening verdict on renders."""
    rid = _rid(recording)
    with closing(connect(db)) as c:
        cands = _rows(c.execute("SELECT c.id AS candidate, c.brief, c.reason, c.status, c.created, m.role, m.start_s, m.end_s "
                                "FROM candidates c JOIN candidate_members m ON m.candidate=c.id WHERE m.recording=? ORDER BY c.id", (rid,)))
        rends = _rows(c.execute("SELECT s.artifact, s.role, r.job, r.run_id FROM render_sources s JOIN renders r ON r.artifact=s.artifact "
                                "WHERE s.recording=? ORDER BY r.job, r.run_id", (rid,)))
    out = [{"type": "candidate", **x} for x in cands]
    for x in rends:
        s = fb.latest(db, x["artifact"])
        out.append({"type": "render", **x, "status": s["status"], "wording": s.get("wording"), "who": s.get("who"),
                    "wording_kind": s.get("wording_kind")})
    return out


def facts(db, recording):
    """Everything the catalog knows about one recording. Raises NotRegistered for a file it has never seen."""
    rid = _rid(recording)
    with closing(connect(db)) as c:
        row = c.execute("SELECT kind, kind_basis, parent, duration_s FROM recordings WHERE id=?", (rid,)).fetchone()
        if row is None:
            raise NotRegistered(f"{recording}: not in the catalog")
        locs = [p for (p,) in c.execute("SELECT path FROM locations WHERE recording=? AND missing_since IS NULL ORDER BY path", (rid,))]
    return {"recording": rid, "kind": row[0], "kind_basis": row[1], "parent": row[2], "duration_s": row[3], "locations": locs,
            "analyses": analyses(db, rid), "claims": claims(db, rid), "stems": stems_of(db, rid),
            "transcripts": transcripts_of(db, rid), "pairings": pairing_history(db, rid)}


# ---------------------------------------------------------------- importing what already exists
LEGACY_NAME = re.compile(r"^(analysis|beats)_(.+)_(\d+)(?:_[^_]+)?\.json$")


def _import_one_draft_cache(db, f):
    """Returns 'imported', 'present' or a skip reason."""
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return f"unreadable: {e}"
    is_beats = f.name.startswith("beats_")
    sibling_ref = None
    if is_beats and isinstance(d, list) and len(d) == 2:
        # Oldest beat caches hold only [beats, downbeats]. The analysis cached beside them under the same
        # name/size key records which file that was; the size check below still applies.
        m = LEGACY_NAME.match(f.name)
        sib = sorted(f.parent.glob(f"analysis_{glob.escape(m.group(2))}_{m.group(3)}*.json")) if m else []
        for s in sib:
            try:
                sibling_ref = json.loads(s.read_text(encoding="utf-8")).get("file")
            except (OSError, ValueError):
                continue
            if sibling_ref:
                break
        if not sibling_ref:
            return "legacy beat list with no sibling analysis naming its file"
        d = {"beats": d[0], "downbeats": d[1]}
    if not isinstance(d, dict):
        return "not a cache record"
    if d.get("source_sha256"):                                    # content-keyed (since 2026-12-01)
        rid, basis = d["source_sha256"], "content hash"
        analyzer = d["tracker"] if is_beats else d["analyzer"]
        settings = {} if is_beats else {"tracker": d.get("tracker"), "target_period": d.get("target_period")}
    else:                                                         # older name/size key: verify before trusting it
        m = LEGACY_NAME.match(f.name)
        ref = d.get("file") or d.get("source") or sibling_ref
        if not m or not ref:
            return "legacy cache without a file path"
        try:
            got = rec.resolve(db, ref)
        except rec.Unresolved as e:
            return f"legacy cache: {e}"
        if Path(got["path"]).stat().st_size != int(m.group(3)):
            return f"legacy cache: {got['path']} is no longer the size the cache was keyed on"
        rid, basis = got["recording"], "legacy name/size cache" + (" (file named by the sibling analysis)" if sibling_ref else "")
        analyzer = "beat_this (legacy draft cache)" if is_beats else "draft-analysis-1 (legacy)"
        settings = {"cache_key": f.name}
    with closing(connect(db)) as c:
        if c.execute("SELECT 1 FROM recordings WHERE id=?", (rid,)).fetchone() is None:
            return f"recording {rid[:12]} is not registered"
    if analysis_present(db, rid, analyzer, "draft-cache", settings):
        return "present"
    record_analysis(db, rid, analyzer, "draft-cache", settings, d, source=str(f), identity_basis=basis)
    return "imported"


def import_draft_caches(db, root):
    """Every automix draft analysis/beat cache under `root`. Source files are only read."""
    report = {"imported": 0, "present": 0, "skipped": []}
    for f in sorted(Path(root).rglob("*.json")):
        if not (f.name.startswith("analysis_") or f.name.startswith("beats_")):
            continue
        r = _import_one_draft_cache(db, f)
        if r in ("imported", "present"):
            report[r] += 1
        else:
            report["skipped"].append(f"{f}: {r}")
    return report


def import_djmix(db, src=None):
    """dj-mix analysis rows (read only). Rows for recordings the catalog has not registered are skipped."""
    src = Path(src or Path(os.environ.get("LOCALAPPDATA", "")) / "dj-mix" / "cache" / "analysis.sqlite3")
    report = {"imported": 0, "present": 0, "skipped": []}
    with closing(sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True)) as s:
        rows = s.execute("SELECT sha256, version, data FROM analyses ORDER BY sha256, version").fetchall()
    for sha, version, data in rows:
        with closing(connect(db)) as c:
            known = c.execute("SELECT 1 FROM recordings WHERE id=?", (sha,)).fetchone()
        if not known:
            report["skipped"].append(f"{sha[:12]} {version}: recording not registered")
            continue
        if analysis_present(db, sha, "dj-mix", version, {}):
            report["present"] += 1
            continue
        record_analysis(db, sha, "dj-mix", version, {}, json.loads(data), source=str(src))
        report["imported"] += 1
    return report


def link_scorevideo(db):
    """One analysis per score-video `tracks` row, pointing at that row (its payload stays where it is)."""
    report = {"linked": 0, "present": 0, "skipped": []}
    with closing(connect(db)) as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tracks'").fetchone():
            return report
        rows = c.execute("SELECT hash, version, data FROM tracks ORDER BY hash, version").fetchall()
        known = {r for (r,) in c.execute("SELECT id FROM recordings")}
    for sha, version, data in rows:
        if sha not in known:
            report["skipped"].append(f"{sha[:12]}: recording not registered")
        elif analysis_present(db, sha, "score-video", version, {}):
            report["present"] += 1
        else:
            record_analysis(db, sha, "score-video", version, {}, json.loads(data), source="score-video tracks",
                            payload_ref=f"tracks:{version}")
            report["linked"] += 1
    return report


def record_stems(db, source, separator, stems, receipt=None, observations=None, within=None):
    """Link stem files to the recording they came from. stems = {name: (path, sha256 from the separator's
    receipt)}. Each file is hashed and must match its receipt, so a stem rewritten after separation is never
    catalogued under the old identity. `within`: the folder a receipt's files must sit in (a receipt cannot
    point at arbitrary files). `observations` = {name: [(field, value)]}. Returns {"linked", "skipped"}."""
    sid = _rid(source)
    n, skipped = 0, []
    with closing(connect(db)) as c, c:
        _require(c, sid)
        for name, (path, sha) in stems.items():
            if within is not None and not rec._under(Path(path).resolve(), [Path(within).resolve()]):
                skipped.append(f"{name}: {path} is outside {within}")
                continue
            if not Path(path).is_file():
                skipped.append(f"{name}: {path} is missing")
                continue
            if rec.file_sha256(path, fresh=True) != sha:           # current bytes, not the in-process cache
                skipped.append(f"{name}: {path} does not match its receipt")
                continue
            _register_derived(c, path, sha, sid, f"stem '{name}' of {sid[:12]} by {separator}")
            if c.execute("SELECT 1 FROM stems WHERE source_recording=? AND separator=? AND stem=?", (sid, separator, name)).fetchone():
                continue
            c.execute("INSERT INTO stems VALUES (?,?,?,?,?,?)", (sid, separator, name, sha, receipt, _now()))
            obs = [(f, v, "measured" if f in MEASURED else "model_estimate", None, None, None)
                   for f, v in (observations or {}).get(name, [])]
            _insert_claims(c, sha, None, obs)
            n += 1
    return {"linked": n, "skipped": skipped}


def import_stems(db, root):
    """automix `manifest.json` and dj-mix `stems.json` receipts under `root`."""
    report = {"imported": 0, "skipped": []}
    for f in sorted(Path(root).rglob("*.json")):
        if f.name not in ("manifest.json", "stems.json"):
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            report["skipped"].append(f"{f}: unreadable: {e}")
            continue
        if f.name == "manifest.json" and "source_sha256" in d:          # automix draft
            src, sep = d["source_sha256"], d["separator"]
            stems = {n: (f.parent / s["file"], s["sha256"]) for n, s in d.get("stems", {}).items()}
            obs = None
        elif f.name == "stems.json" and "sha256" in d:                  # dj-mix
            src, sep = d["sha256"], f"{d['model']} weights={d['weights_sha256'][:12]} {d.get('model_packages', '')}".strip()
            stems = {n: (Path(p), d["stem_hashes"][n]) for n, p in d.get("stems", {}).items() if n in d.get("stem_hashes", {})}
            diag = d.get("diagnostics", {})
            obs = {n: [("stem_to_source_db", v)] + ([("stem_quality", d["stem_quality"][n]["status"])] if n in d.get("stem_quality", {}) else [])
                   for n, v in diag.get("stem_to_source_db", {}).items()}
        else:
            continue
        try:
            got = record_stems(db, src, sep, stems, receipt=str(f), observations=obs, within=f.parent)
            report["imported"] += got["linked"]
            report["skipped"] += [f"{f}: {x}" for x in got["skipped"]]
        except NotRegistered as e:
            report["skipped"].append(f"{f}: {e}")
    return report


def import_transcripts(db, root, library=None):
    """`words/transcripts/<name>.json` files. Their audio is identified by file name inside the same job folder (or
    the music library) AND by duration within 0.1 s; anything else is reported unlinked, never guessed."""
    library = Path(library or LIBRARY)
    report = {"imported": 0, "present": 0, "unlinked": []}
    for t in sorted(Path(root).rglob("*.json")):
        if t.parent.name != "transcripts" or t.parent.parent.name != "words":
            continue
        with closing(connect(db)) as c:
            if c.execute("SELECT 1 FROM transcripts WHERE source=?", (str(t),)).fetchone():
                report["present"] += 1
                continue
        payload = json.loads(t.read_text(encoding="utf-8"))
        job, want = t.parent.parent.parent, payload.get("audio_duration_secs")
        cands = [p for d in (job / "draft", job, library) if d.is_dir() for p in d.glob(f"{glob.escape(t.stem)}.*")
                 if p.suffix.lower() in rec.AUDIO_EXT]
        match, why = None, "no audio file with that name in the job folder or the library"
        for p in cands:
            sha = rec.file_sha256(p)
            with closing(connect(db)) as c:
                row = c.execute("SELECT duration_s FROM recordings WHERE id=?", (sha,)).fetchone()
            dur = row[0] if row and row[0] is not None else rec.probe(p)["duration_s"]
            if row is None:
                why = f"{p} is not registered"
            elif want is None or dur is None or abs(dur - want) > 0.1:
                why = f"{p} lasts {dur} s, transcript says {want} s"
            else:
                match = sha
                break
        if match is None:
            report["unlinked"].append(f"{t}: {why}")
            continue
        psha = _put(db, payload)
        with closing(connect(db)) as c, c:
            c.execute("INSERT INTO transcripts(recording, engine, language, payload_sha256, identity_basis, source, created) "
                      "VALUES (?,?,?,?,?,?,?)", (match, "elevenlabs-scribe", payload.get("language_code"), psha, "name + duration", str(t), _now()))
            _insert_claims(c, match, None, [("line", ln["text"], "model_estimate", None, ln["start"], ln["end"])
                                            for ln in automix_words.sentences(payload)])
        report["imported"] += 1
    return report


def status(db):
    with closing(connect(db)) as c:
        def count(table):
            return c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        return {"analyses": count("analyses"),
                "analyses_by_analyzer": dict(c.execute("SELECT analyzer, COUNT(*) FROM analyses GROUP BY analyzer ORDER BY analyzer")),
                "claims_by_kind": dict(c.execute("SELECT kind, COUNT(*) FROM claims GROUP BY kind")),
                "stems": count("stems"), "transcripts": count("transcripts"), "candidates": count("candidates"),
                "recordings_with_analyses": c.execute("SELECT COUNT(DISTINCT recording) FROM analyses").fetchone()[0]}


# ---------------------------------------------------------------- CLI
def _show(db, target):
    try:
        f = facts(db, target)
    except NotRegistered:
        print(f"{target}: not in the catalog (register it with recordings.py scan)")
        return 1
    print(f"recording {f['recording']}\nkind: {f['kind']} ({f['kind_basis']})" + (f"\nparent: {f['parent']}" if f["parent"] else ""))
    for p in f["locations"]:
        print("  at", p)
    print(f"analyses ({len(f['analyses'])}):")
    for a in f["analyses"]:
        print(f"  {a['analyzer']} {a['version']}  [{a['identity_basis']}]")
    by_kind = {}
    for cl in f["claims"]:
        by_kind.setdefault(cl["kind"], []).append(cl)
    for kind in KINDS:
        rows = by_kind.get(kind, [])
        if not rows:
            continue
        print(f"{kind} ({len(rows)}):")
        for cl in rows[:25]:
            span = f" {cl['start_s']:.2f}-{cl['end_s']:.2f}s" if cl["start_s"] is not None and cl["end_s"] is not None else ""
            conf = f" conf {cl['confidence']:.2f}" if cl["confidence"] is not None else ""
            who = f" by {cl['author']}" if cl["author"] else ""
            print(f"  {cl['field']}{span}: {cl['value']}{conf}{who}")
        if len(rows) > 25:
            print(f"  ... {len(rows) - 25} more")
    for s in f["stems"]:
        print(f"stem {s['stem']} ({s['separator']}): {s['stem_recording'][:12]}")
    for t in f["transcripts"]:
        print(f"transcript {t['engine']} [{t['identity_basis']}]: {t['source']}")
    for h in f["pairings"]:
        if h["type"] == "candidate":
            print(f"candidate #{h['candidate']} as {h['role']} ({h['status']}): {h['brief']}")
        else:
            print(f"render {h['job']} {h['run_id'] or ''} as {h['role']}: {h['status'].upper()}" + (f" - {h['who']} ({h['wording_kind']}): {h['wording']}" if h.get("wording") else ""))
    return 0


def main(argv):
    if hasattr(sys.stdout, "reconfigure"):          # a song name outside the console code page must not crash a command
        sys.stdout.reconfigure(errors="replace")
    if not argv:
        print(__doc__)
        return 2
    cmd, args = argv[0], argv[1:]
    db = rec.default_db()

    def opt(flag):
        return args[args.index(flag) + 1] if flag in args else None

    if cmd == "import":
        for root in args:
            r = import_draft_caches(db, root)
            print(root, "caches:", r["imported"], "imported,", r["present"], "present,", len(r["skipped"]), "skipped")
            for s in r["skipped"]:
                print("  skipped", s)
            st = import_stems(db, root)
            print(root, "stems:", st["imported"], "skipped:", len(st["skipped"]))
            for s in st["skipped"]:
                print("  skipped", s)
            tr = import_transcripts(db, root)
            print(root, "transcripts:", tr["imported"], "present:", tr["present"], "unlinked:", len(tr["unlinked"]))
            for s in tr["unlinked"]:
                print("  unlinked", s)
    elif cmd == "import-djmix":
        r = import_djmix(db, args[0] if args else None)
        print("dj-mix:", r["imported"], "imported,", r["present"], "present,", len(r["skipped"]), "skipped")
        for s in r["skipped"]:
            print("  skipped", s)
    elif cmd == "import-stems":
        for root in args:
            r = import_stems(db, root)
            print(root, "stems:", r["imported"], "skipped:", len(r["skipped"]))
            for s in r["skipped"]:
                print("  skipped", s)
    elif cmd == "link-scorevideo":
        r = link_scorevideo(db)
        print("score-video:", r["linked"], "linked,", r["present"], "present,", len(r["skipped"]), "skipped")
    elif cmd == "show":
        return max([_show(db, a) for a in args] or [2])
    elif cmd == "annotate":
        file, field, value = args[:3]
        print("claim", annotate(db, file, field, value, author=opt("--author") or "Pete", note=opt("--note"),
                                start_s=float(opt("--start")) if opt("--start") else None,
                                end_s=float(opt("--end")) if opt("--end") else None))
    elif cmd == "list":
        for r in list_recordings(db, opt("--kind") or "original"):
            print(r["id"][:12], r["path"])
    elif cmd == "status":
        print(json.dumps(status(db), indent=1))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
