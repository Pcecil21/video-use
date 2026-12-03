"""Listening feedback tied to the exact audio Pete heard (DJ Lab Phase 2 feedback slice, Phase 8 rules).

Why this exists: before 2026-12-01 his verdicts lived in three places in three formats (ratings.jsonl per automix
job, listening-feedback.jsonl in hand-built jobs, HANDOFF prose). Nothing connected a verdict to the bytes he
heard or to the songs in it, so a rejected pairing could be drafted again, a placeholder rating ("your note
here") counted as his opinion, and `automix next` could answer "it sounds like two songs" by nudging reverb.

Storage: three tables in the score-video catalog (library.sqlite3), beside `recordings` and `locations`:

  renders         one row per audio artifact Pete can listen to, keyed by the SHA-256 of that file
                  (recordings.id). Run id, job label, parent render or parent run when known.
  render_sources  which ORIGINAL library recordings a render is built from, and in what role (vocal, bed,
                  drop, speech ...). This is what makes a pairing rememberable by content, not by file name.
  feedback        append-only. Who said it, the wording and how faithful that wording is, status, an explicit
                  rating only when one was given, issue categories (and who assigned them), the revision
                  hypothesis, and what a later comparison showed. The newest row for a render is its current state.

Rules the code enforces:
  - A rating is stored only when one was explicitly given; nothing is parsed out of a comment.
  - Placeholder notes ("your note here") keep their row for history but are marked excluded.
  - Approval belongs to one artifact. A revision of an approved render starts unreviewed.
  - A render whose latest feedback is a rejection, or names anything beyond vocal level, cannot be the base
    for numeric tuning (`automix next`): those complaints need a structural change.
  - A song combination that contains a rejected pairing is refused by `automix draft` unless the caller states
    what has materially changed (--revisit "...").

Usage (DJ env python):
  python feedback.py add <audio file> --status rejected --who Pete --wording "..." [--verbatim|--paraphrase]
                         [--rating 3] [--categories cohesion,drop_impact --categories-by agent] [--hypothesis "..."]
  python feedback.py register-run <run folder>
  python feedback.py import-logs <archive root> [...]        # ratings.jsonl + listening-feedback.jsonl
  python feedback.py import-manifest <manifest.json>         # sources, quoted HANDOFF feedback, categories
  python feedback.py check <song> <song> [...] [--revisit "what changed"]
  python feedback.py show [<job label>]
  python feedback.py baseline [<job label>]
"""
import json
import re
import sys
import time
from contextlib import closing
from pathlib import Path

import automix_ratings as ratings
import recordings as rec

STATUSES = ("approved", "rejected", "partially_improved", "no_verdict", "unreviewed")
CATEGORIES = ("vocal_clarity", "stem_artifacts", "timing", "harmonic_fit", "cohesion", "instrumentation",
              "drop_impact", "emotion", "structure", "repetition")
# The only complaint automix's numeric tunables (vocal level, ride, hall, delay) can actually answer.
MIX_LEVEL = {"vocal_clarity"}
# How faithful `wording` is: Pete's exact words, a paraphrase, or text an agent wrote down for him (unverified).
WORDING_KINDS = ("verbatim", "paraphrase", "recorded_by_agent", "none")
# Roles whose recordings do not define a musical pairing (a speech clip can be swapped without changing it).
SPEECH_ROLE = re.compile(r"^speech|narrat", re.I)
PLACEHOLDER = ratings.PLACEHOLDER

# Old listening-feedback.jsonl status words -> the statuses above. Anything else stops the import loudly.
LEGACY_STATUS = {"rejected": "rejected", "unapproved": "no_verdict", "unreviewed": "unreviewed", "approved": "approved",
                 "continuity improved; drop needs revision": "partially_improved"}


def is_placeholder(note):
    return bool(note) and bool(PLACEHOLDER.search(note))


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def connect(db=None):
    c = rec.connect(db)
    c.executescript("""
        CREATE TABLE IF NOT EXISTS renders(
          artifact TEXT PRIMARY KEY,      -- recordings.id of the audio file
          run_id TEXT, job TEXT,          -- job: a label (folder name), not a path; archives move
          parent_artifact TEXT, parent_run TEXT,
          registered TEXT);
        CREATE INDEX IF NOT EXISTS renders_run ON renders(run_id);
        CREATE TABLE IF NOT EXISTS render_sources(
          artifact TEXT NOT NULL, recording TEXT NOT NULL, role TEXT NOT NULL,
          PRIMARY KEY(artifact, recording, role));
        CREATE TABLE IF NOT EXISTS feedback(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          artifact TEXT NOT NULL,
          who TEXT NOT NULL,
          wording TEXT, wording_kind TEXT NOT NULL,
          given_at TEXT, recorded_at TEXT NOT NULL,
          source TEXT NOT NULL,           -- where this row came from (conversation, file:line ...)
          scope TEXT,                     -- what was listened to, if known (full mix, 0:20-0:40 ...)
          status TEXT NOT NULL,
          rating INTEGER, rating_excluded TEXT,
          categories TEXT, categories_by TEXT,   -- JSON list; 'human' or 'agent' (an agent's reading is a hypothesis)
          hypothesis TEXT,                -- cause of the complaint, as understood when revising
          comparison TEXT, compared_to TEXT);    -- result of the next A/B and the artifact it was compared with
        CREATE INDEX IF NOT EXISTS feedback_artifact ON feedback(artifact);
    """)
    return c


def _sha(x):
    """A recording id from a path or an id."""
    return x if isinstance(x, str) and re.fullmatch(r"[0-9a-f]{64}", x) else rec.file_sha256(x)


def register_render(db, audio, job=None, run_id=None, sources=(), parent=None, parent_run=None, quiet=False):
    """Register an audio file Pete can listen to. `sources` = [(role, path or recording id)]; paths are resolved by
    content (a moved library still works); sources_of keeps the original recordings among them. The first registration's
    job and run id stand. `quiet` suppresses per-source messages (run specs list many stems that are not
    originals). Returns the artifact id."""
    audio = Path(audio)
    sha = rec.file_sha256(audio)
    with closing(connect(db)) as c, c:
        rec._ensure_recording(c, sha, audio, "derived", "registered render", audio.stat().st_size)
        rec._put_location(c, audio, sha, audio.stat())
        c.execute("""INSERT INTO renders(artifact, run_id, job, parent_artifact, parent_run, registered) VALUES (?,?,?,?,?,?)
                     ON CONFLICT(artifact) DO UPDATE SET run_id=COALESCE(run_id, excluded.run_id), job=COALESCE(job, excluded.job),
                       parent_artifact=COALESCE(excluded.parent_artifact, parent_artifact),
                       parent_run=COALESCE(excluded.parent_run, parent_run)""",
                  (sha, run_id, job, parent, parent_run, _now()))
    for role, src in sources:
        try:
            # resolve() verifies content at the path, or follows the recording to where it lives now
            rid = str(src) if re.fullmatch(r"[0-9a-f]{64}", str(src)) else rec.resolve(db, src)["recording"]
        except rec.Unresolved as e:
            if not quiet:
                print(f"source not linked ({role}): {e}")
            continue
        # Every resolved source is kept. Which of them define the pairing is decided when it is read (sources_of),
        # so a song first seen as 'unclassified' counts as soon as a library scan classifies it as an original.
        with closing(connect(db)) as c, c:
            c.execute("INSERT OR IGNORE INTO render_sources VALUES (?,?,?)", (sha, rid, role))
    return sha


def register_run(db, run_dir, job=None, spec=None):
    """Register an automix run folder: its mix audio, run id, parent run and the original songs it was built from
    (spec sources that are library originals, plus notes.drafted_from). `spec` is used when the folder has no
    spec.json (the ratings log holds every run's spec). Returns the artifact Pete would hear: mix.mp3 when
    present, else mix.wav."""
    run_dir = Path(run_dir)
    if (run_dir / "spec.json").is_file():
        spec = json.loads((run_dir / "spec.json").read_text(encoding="utf-8-sig"))
    if spec is None:
        raise FileNotFoundError(f"{run_dir}: no spec.json and no spec given")
    prov_file = run_dir / "provenance.json"
    prov = json.loads(prov_file.read_text()) if prov_file.is_file() else {}
    notes = spec.get("notes") if isinstance(spec.get("notes"), dict) else {}
    sources = [(k, v["file"]) for k, v in spec.get("sources", {}).items() if isinstance(v, dict) and v.get("file")]
    sources += [(k, v) for k, v in (notes.get("drafted_from") or {}).items() if isinstance(v, str)]
    job = job or (run_dir.parent.parent.name if run_dir.parent.name == "runs" else None)
    if job == "automix":                                    # <job>/automix/runs/<id>
        job = run_dir.parent.parent.parent.name
    primary = None
    for name in ("mix.mp3", "mix.wav"):
        f = run_dir / name
        if f.is_file():
            a = register_render(db, f, job=job, run_id=run_dir.name, sources=sources, parent_run=prov.get("parent"), quiet=True)
            primary = primary or a
    if primary is None:
        raise FileNotFoundError(f"{run_dir}: no mix.mp3 or mix.wav")
    if not sources_of(db, primary):
        print(f"WARNING {run_dir}: no original library recording could be linked; its pairing cannot be remembered")
    return primary


def add(db, artifact, who, wording, wording_kind, status, source, rating=None, rating_excluded=None, scope=None,
        categories=None, categories_by=None, hypothesis=None, given_at=None, comparison=None, compared_to=None):
    """Append one feedback row. `artifact` is a recording id or the audio file itself."""
    if status not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}, got {status!r}")
    if wording_kind not in WORDING_KINDS:
        raise ValueError(f"wording_kind must be one of {WORDING_KINDS}, got {wording_kind!r}")
    bad = [x for x in categories or () if x not in CATEGORIES]
    if bad:
        raise ValueError(f"unknown categories {bad}; use {CATEGORIES}")
    if categories and categories_by not in ("human", "agent"):
        raise ValueError("categories_by must say who assigned the categories: 'human' or 'agent'")
    if rating is not None and (not isinstance(rating, int) or not 1 <= rating <= 5):
        raise ValueError(f"rating must be a whole number 1-5 that was explicitly given, got {rating!r}")
    sha = _sha(str(artifact))
    with closing(connect(db)) as c, c:
        if not c.execute("SELECT 1 FROM renders WHERE artifact=?", (sha,)).fetchone():
            raise LookupError(f"{artifact}: register the render first (register_render / register-run)")
        cur = c.execute("""INSERT INTO feedback(artifact, who, wording, wording_kind, given_at, recorded_at, source, scope, status,
                             rating, rating_excluded, categories, categories_by, hypothesis, comparison, compared_to)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (sha, who, wording, wording_kind, given_at, _now(), source, scope, status, rating, rating_excluded,
                         json.dumps(categories) if categories else None, categories_by if categories else None,
                         hypothesis, comparison, compared_to))
        return cur.lastrowid


def _row(c, r):
    cols = [d[0] for d in c.description]
    d = dict(zip(cols, r))
    d["categories"] = json.loads(d["categories"]) if d.get("categories") else []
    return d


def latest(db, artifact):
    """Current state of one render: its newest feedback row, or 'unreviewed' when nobody has said anything."""
    sha = _sha(artifact)
    with closing(connect(db)) as c:
        cur = c.execute("SELECT * FROM feedback WHERE artifact=? ORDER BY id DESC LIMIT 1", (sha,))
        r = cur.fetchone()
        return _row(cur, r) if r else {"artifact": sha, "status": "unreviewed", "rating": None, "categories": []}


def sources_of(db, artifact):
    """The original library recordings a render is built from. Stems (derived), our own exports (generated) and
    songs no scan has classified yet are left out: they do not define a musical pairing."""
    with closing(connect(db)) as c:
        return [{"recording": r, "role": role} for r, role in
                c.execute("SELECT s.recording, s.role FROM render_sources s JOIN recordings r ON r.id = s.recording "
                          "WHERE s.artifact=? AND r.kind='original' ORDER BY s.role", (_sha(artifact),))]


def pairing_key(db, artifact):
    """The original recordings that define a render's musical pairing (speech/narration roles excluded)."""
    return frozenset(s["recording"] for s in sources_of(db, artifact) if not SPEECH_ROLE.search(s["role"]))


DECISIVE = ("approved", "rejected", "partially_improved")


def rejected_pairings(db, recording_ids):
    """Pairings contained in `recording_ids` whose newest decisive verdict (approved / rejected / partially
    improved, across every render of that pairing) is a rejection. A later render of the same songs that Pete
    heard as better clears it: the relationship was changed and he said so. A comment with no verdict does not."""
    want = set(recording_ids)
    with closing(connect(db)) as c:
        arts = [a for (a,) in c.execute("SELECT artifact FROM renders")]
    newest = {}                                         # pairing key -> (feedback row id, artifact, state)
    for a in arts:
        key = pairing_key(db, a)
        if len(key) < 2 or not key <= want:
            continue
        with closing(connect(db)) as c:
            cur = c.execute(f"SELECT * FROM feedback WHERE artifact=? AND status IN ({','.join('?' * len(DECISIVE))}) "
                            "ORDER BY id DESC LIMIT 1", (a, *DECISIVE))
            r = cur.fetchone()
            state = _row(cur, r) if r else None
        if state and (key not in newest or state["id"] > newest[key][0]):
            newest[key] = (state["id"], a, state)
    hits = []
    for key, (_, a, state) in newest.items():
        if state["status"] == "rejected":
            with closing(connect(db)) as c:
                job, run = c.execute("SELECT job, run_id FROM renders WHERE artifact=?", (a,)).fetchone()
            hits.append({"artifact": a, "job": job, "run_id": run, "pairing": sorted(key), "wording": state.get("wording"),
                         "who": state.get("who"), "categories": state["categories"], "hypothesis": state.get("hypothesis")})
    return hits


def pairing_gate(db, paths, revisit=None):
    """Check a proposed song combination against rejected pairings before any analysis or separation is spent.
    ok=False means: this exact relationship was rejected; say what is materially different (revisit) or pick
    other songs. Files the catalog has never seen are listed (they cannot be checked), not blocked."""
    ids, unregistered = [], []
    with closing(connect(db)) as c:
        for p in paths:
            sha = rec.file_sha256(p)
            ids.append(sha)
            if not c.execute("SELECT 1 FROM recordings WHERE id=?", (sha,)).fetchone():
                unregistered.append(str(p))
    hits = rejected_pairings(db, ids)
    return {"ok": not hits or bool(revisit), "rejected": hits, "revisit": revisit, "unregistered": unregistered}


def blocked_runs(db, run_ids):
    """Runs that must not be the base for numeric tuning, with the reason: latest feedback is a rejection, or it
    names a problem the numeric tunables cannot fix (anything beyond vocal level)."""
    out = {}
    with closing(connect(db)) as c:
        rows = c.execute(f"SELECT artifact, run_id FROM renders WHERE run_id IN ({','.join('?' * len(run_ids))})",
                         list(run_ids)).fetchall() if run_ids else []
    for art, run in rows:
        with closing(connect(db)) as c:
            cur = c.execute("SELECT * FROM feedback WHERE artifact=? ORDER BY id", (art,))
            hist = [_row(cur, r) for r in cur.fetchall()]
        # Same rule as rejected_pairings: a comment with no verdict changes nothing. The newest decisive verdict
        # decides a rejection; a structural complaint stands until a later approval.
        verdict = next((h for h in reversed(hist) if h["status"] in DECISIVE), None)
        complaint = next((h for h in reversed(hist) if h["categories"]), None)
        structural = [x for x in complaint["categories"] if x not in MIX_LEVEL] if complaint else []
        if verdict and verdict["status"] == "rejected":
            out[run] = f"rejected: {verdict.get('wording') or '(no wording)'}"
        elif structural and not (verdict and verdict["status"] == "approved" and verdict["id"] > complaint["id"]):
            out[run] = f"needs a structural revision ({', '.join(structural)}): {complaint.get('wording') or ''}"
    return out


def baseline(db, job=None):
    """The newest render whose own latest *decisive* verdict (approved / rejected / partially improved) is an
    approval. A later score or comment with no verdict (status no_verdict, e.g. from `automix.py rate`) does
    not revoke it; only a later rejection or partial verdict does. Descendants never inherit it."""
    with closing(connect(db)) as c:
        arts = [a for (a,) in c.execute("SELECT artifact FROM renders" + (" WHERE job=?" if job else ""), (job,) if job else ())]
    best = None
    for a in arts:
        with closing(connect(db)) as c:
            cur = c.execute(f"SELECT * FROM feedback WHERE artifact=? AND status IN ({','.join('?' * len(DECISIVE))}) "
                            "ORDER BY id DESC LIMIT 1", (a, *DECISIVE))
            r = cur.fetchone()
            s = _row(cur, r) if r else None
        if s and s["status"] == "approved" and (best is None or s["id"] > best["id"]):
            best = s
    return best


# ---------------------------------------------------------------- importing what already exists
def _seen(db, source):
    with closing(connect(db)) as c:
        return c.execute("SELECT 1 FROM feedback WHERE source=?", (source,)).fetchone() is not None


def import_ratings_log(db, log):
    """Ratings from an automix ratings.jsonl. Each becomes a feedback row on that run's mix audio with the
    explicit rating; a rating carries no verdict by itself (status no_verdict). Placeholder notes are kept and
    marked excluded. Re-running is safe: rows already imported (same file:line) are skipped."""
    log = Path(log)
    specs = {k: v["spec"] for k, v in ratings.history(log).items()}
    n = 0
    for i, line in enumerate(log.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        e = json.loads(line)
        if e.get("type") != "rating":
            continue
        src = f"{log}:{i}"
        if _seen(db, src):
            continue
        run = log.parent / "runs" / e["id"]
        if not run.is_dir():
            print(f"skipped {src}: run folder {run} not found")
            continue
        art = register_run(db, run, spec=specs.get(e["id"]))
        ph = is_placeholder(e.get("note"))
        add(db, art, who="unknown" if ph else "Pete", wording=e.get("note") or None, wording_kind="recorded_by_agent",
            status="no_verdict", source=src, rating=int(e["score"]), rating_excluded="placeholder note" if ph else None,
            given_at=e.get("time"))
        n += 1
    return n


def import_feedback_jsonl(db, path):
    """listening-feedback.jsonl lines (hand-built jobs). The text was written by an agent from the conversation,
    so wording_kind is recorded_by_agent. Status words are mapped through LEGACY_STATUS; an unknown word stops
    the import rather than guessing."""
    path = Path(path)
    job = path.parent
    n = 0
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        e = json.loads(line)
        src = f"{path}:{i}"
        if _seen(db, src):
            continue
        if e["status"] not in LEGACY_STATUS:
            raise ValueError(f"{src}: unknown status {e['status']!r}; add it to LEGACY_STATUS deliberately")
        audio = job / e["artifact"]
        run = audio.parent if audio.parent.parent.name == "runs" else None
        art = register_run(db, run) if run and (run / "spec.json").is_file() else register_render(db, audio, job=job.name)
        if run:      # the file listened to may be mix.mp3 or mix.wav; attach the row to that exact file
            art = register_render(db, audio, job=job.name, run_id=run.name)
        add(db, art, who="Pete", wording=e.get("feedback"), wording_kind="recorded_by_agent",
            status=LEGACY_STATUS[e["status"]], source=src, given_at=e.get("recorded"))
        n += 1
    return n


def import_manifest(db, manifest):
    """A reviewed JSON file of things the logs do not hold: which songs hand-built renders use, feedback quoted in
    HANDOFF prose, and an agent's category reading of a complaint (stored as categories_by='agent').

    {"entries": [{"audio": path, "job": label, "run_id": opt, "parent": opt audio path, "run": opt run folder,
                  "sources": [[role, library path], ...],
                  "feedback": [{add() keyword arguments}],
                  "annotate": {"categories": [...], "hypothesis": "..."}}]}   # applied to rows without categories
    """
    data = json.loads(Path(manifest).read_text(encoding="utf-8"))
    counts = {"renders": 0, "feedback": 0, "annotated": 0}
    for e in data["entries"]:
        parent = register_render(db, e["parent"]) if e.get("parent") else None    # its own entry sets its job
        if e.get("run"):                                # an automix run folder: sources come from its spec
            art = register_run(db, e["run"], job=e.get("job"))
        else:
            art = register_render(db, e["audio"], job=e.get("job"), run_id=e.get("run_id"),
                                  sources=[tuple(s) for s in e.get("sources", [])], parent=parent)
        counts["renders"] += 1
        for f in e.get("feedback", []):
            if _seen(db, f["source"]):
                continue
            add(db, art, **f)
            counts["feedback"] += 1
        if e.get("annotate"):
            a = e["annotate"]
            bad = [x for x in a.get("categories", []) if x not in CATEGORIES]
            if bad:
                raise ValueError(f"{e['audio']}: unknown categories {bad}")
            with closing(connect(db)) as c, c:
                counts["annotated"] += c.execute(
                    "UPDATE feedback SET categories=?, categories_by='agent', hypothesis=COALESCE(hypothesis, ?) "
                    "WHERE artifact=? AND categories IS NULL", (json.dumps(a.get("categories")), a.get("hypothesis"), art)).rowcount
    return counts


# ---------------------------------------------------------------- CLI
def _describe(db, art):
    with closing(connect(db)) as c:
        r = c.execute("SELECT job, run_id FROM renders WHERE artifact=?", (art,)).fetchone()
        path = c.execute("SELECT path FROM locations WHERE recording=? AND missing_since IS NULL ORDER BY path LIMIT 1", (art,)).fetchone()
        names = {rid: Path(p).stem for rid, p in c.execute(
            "SELECT recording, path FROM locations WHERE missing_since IS NULL AND recording IN "
            "(SELECT recording FROM render_sources WHERE artifact=?)", (art,))}
    srcs = ", ".join(f"{s['role']}={names.get(s['recording'], s['recording'][:10])}" for s in sources_of(db, art))
    return f"{r[0] if r else '?'} {('run ' + r[1]) if r and r[1] else ''} {path[0] if path else art[:12]}\n    sources: {srcs or 'unknown'}"


def main(argv):
    sys.stdout.reconfigure(errors="replace")
    if not argv:
        print(__doc__)
        return 2
    cmd, args = argv[0], argv[1:]
    db = rec.default_db()

    def opt(flag):
        return args[args.index(flag) + 1] if flag in args else None

    if cmd == "add":
        cats = opt("--categories").split(",") if opt("--categories") else None
        kind = "verbatim" if "--verbatim" in args else "paraphrase" if "--paraphrase" in args else "recorded_by_agent"
        print("feedback row", add(db, args[0], who=opt("--who") or "Pete", wording=opt("--wording"), wording_kind=kind,
                                  status=opt("--status"), source=opt("--source") or "conversation",
                                  rating=int(opt("--rating")) if opt("--rating") else None, scope=opt("--scope"),
                                  categories=cats, categories_by=opt("--categories-by"), hypothesis=opt("--hypothesis"),
                                  comparison=opt("--comparison"), compared_to=opt("--compared-to")))
    elif cmd == "register-run":
        for r in args:
            print(r, register_run(db, r))
    elif cmd == "import-logs":
        for root in args:
            for log in sorted(Path(root).rglob("ratings.jsonl")):
                print(log, "ratings:", import_ratings_log(db, log))
            for log in sorted(Path(root).rglob("listening-feedback.jsonl")):
                print(log, "feedback:", import_feedback_jsonl(db, log))
    elif cmd == "import-manifest":
        for m in args:
            print(m, import_manifest(db, m))
    elif cmd == "check":
        files = [a for i, a in enumerate(args) if a != "--revisit" and (i == 0 or args[i - 1] != "--revisit")]
        g = pairing_gate(db, files, revisit=opt("--revisit"))
        for h in g["rejected"]:
            print(f"REJECTED BEFORE: {_describe(db, h['artifact'])}\n    {h['who']}: {h['wording']}")
        for u in g["unregistered"]:
            print("not in catalog (cannot check):", u)
        print("ok" if g["ok"] else "blocked: state what is materially different with --revisit, or choose other songs")
        return 0 if g["ok"] else 3
    elif cmd in ("show", "baseline"):
        job = args[0] if args else None
        if cmd == "baseline":
            b = baseline(db, job)
            print(f"approved baseline: {_describe(db, b['artifact'])}\n    {b['who']}: {b['wording']}" if b else
                  "no approved baseline" + (f" for {job}" if job else "") + " (no render has an approval of its own)")
            return 0 if b else 1
        with closing(connect(db)) as c:
            arts = [a for (a,) in c.execute("SELECT artifact FROM renders" + (" WHERE job=?" if job else "") + " ORDER BY job, run_id",
                                            (job,) if job else ())]
        for a in arts:
            s = latest(db, a)
            if s["status"] == "unreviewed" and "id" not in s:
                continue
            rating = f" rating {s['rating']}" + (f" (EXCLUDED: {s['rating_excluded']})" if s.get("rating_excluded") else "") if s.get("rating") else ""
            cats = f" [{', '.join(s['categories'])} by {s['categories_by']}]" if s["categories"] else ""
            print(f"{s['status'].upper()}{rating}{cats}  {_describe(db, a)}\n    {s.get('who')} ({s.get('wording_kind')}): {s.get('wording')}")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
