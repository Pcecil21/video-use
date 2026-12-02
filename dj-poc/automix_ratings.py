"""Ratings log and next-variant proposer for automix renders.

What "auto-improve" means here: nothing in this project can hear, so Pete's 1-5 rating is the only judge of
taste. This module does the bookkeeping around that judgement:

  - every render is recorded with the exact spec that produced it and whether its scorecard passed;
  - Pete's ratings and notes are appended to the same log (append-only JSON lines, so nothing is ever lost);
  - `next_variant` picks the best-rated render that passed its checks and changes exactly ONE declared
    tunable by one step, preferring the direction his ratings have already favoured.

Free-text notes ("drums sound cheap") are not interpreted by code. They are surfaced by the CLI so a person or
an agent can act on them by editing the spec.
"""
import copy
import hashlib
import json
import re
import time
from pathlib import Path

# keys that do not change how a render sounds, so they are not part of its identity
_NOT_SETTINGS = ("name", "out_dir", "notes", "source_identity", "source_unresolved", "resolved_from")
STEPS = 4            # a tunable's range is walked in this many steps
TIE_BREAK_AXIS = "CE"   # listening-scorer axis used only to split renders Pete scored equally
# Notes that are template text, not a verdict. feedback.py uses this same pattern.
PLACEHOLDER = re.compile(r"your note here|^\s*(todo|tbd|xxx|note|n/?a)\s*$|<[^>]*note[^>]*>", re.I)


def spec_core(spec):
    """The parts of a spec that change how a render sounds (everything but name, output folder and notes)."""
    return {k: v for k, v in spec.items() if k not in _NOT_SETTINGS}


def spec_id(spec):
    """Short stable id for a spec's settings. Since 2026-12-01 this is NOT a render id: renders are named by
    automix.render_id, which also covers source audio, kit samples, code and tools. Logs written before then
    use this id for their runs; both kinds of id can appear in one log."""
    return hashlib.sha1(json.dumps(spec_core(spec), sort_keys=True).encode()).hexdigest()[:10]


def _append(log, entry):
    log = Path(log)
    log.parent.mkdir(parents=True, exist_ok=True)
    entry["time"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def _entries(log):
    log = Path(log)
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def record_run(log, spec, passed, change=None, listen=None, run_id=None):
    """Note that a spec was rendered, whether its scorecard passed, and the local listening scores if any.
    `run_id` is the render's id (automix.render_id); without it the settings id is used, as in older logs."""
    rid = run_id or spec_id(spec)
    _append(log, {"type": "run", "id": rid, "settings_id": spec_id(spec), "spec": spec, "passed": bool(passed),
                  "change": change, "listen": listen})
    return rid


def history(log):
    """Everything known per render id: spec, scorecard result, latest score, all notes, render order."""
    out = {}
    for e in _entries(log):
        if e["type"] == "run":
            prev = out.get(e["id"], {})
            out[e["id"]] = {"spec": e["spec"], "passed": e["passed"], "change": e.get("change"),
                            "listen": e.get("listen") or prev.get("listen"),
                            "score": prev.get("score"), "notes": prev.get("notes", []), "order": len(out) if not prev else prev["order"]}
        elif e["type"] == "rating" and e["id"] in out:
            # A placeholder ("your note here") is not Pete's opinion. The line stays in the log for history; it
            # never counts as a score. Found 2026-12-01 in the Trio log, where it was the only rating.
            if PLACEHOLDER.search(e.get("note") or ""):
                out[e["id"]].setdefault("ignored", []).append(e)
                continue
            out[e["id"]]["score"] = e["score"]
            if e.get("note"):
                out[e["id"]]["notes"].append(e["note"])
    return out


def rate(log, run_id, score, note="", db=None):
    """Record Pete's verdict on one render. The latest score for an id wins; every note is kept.

    With `db` (the score-video catalog), the rating is also copied into its feedback table, which is what
    pairing_gate, blocked_runs and threshold calibration read. Without this a score lived only in the job's
    ratings.jsonl until someone ran `feedback.py import-logs` by hand. The copy reuses
    feedback.import_ratings_log: it imports every rating line not yet in the catalog (keyed by file:line),
    so re-rating never duplicates a row and older unimported ratings in the same log are backfilled.
    The log line is written first, so a catalog failure never loses the rating; it is raised, not hidden."""
    if not isinstance(score, int) or not 1 <= score <= 5:
        raise ValueError(f"score must be a whole number from 1 to 5, got {score!r}")
    if run_id not in history(log):
        raise KeyError(f"no render with id {run_id} in {log}")
    _append(log, {"type": "rating", "id": run_id, "score": score, "note": note})
    if db is None:
        return 0
    import feedback                      # imported here: feedback imports this module (circular at load time)
    run = Path(log).parent / "runs" / run_id
    if not run.is_dir():                 # the importer would only print "skipped"; a lost catalog copy must be loud
        raise FileNotFoundError(f"rating saved to {log}, but not to the catalog: run folder {run} not found")
    return feedback.import_ratings_log(db, log)


def _get(spec, dotted):
    node = spec
    for part in dotted.split("."):
        node = node[part]
    return node


def _set(spec, dotted, value):
    node = spec
    parts = dotted.split(".")
    for part in parts[:-1]:
        node = node[part]
    node[parts[-1]] = value


def _with(spec, dotted, value):
    new = copy.deepcopy(spec)
    _set(new, dotted, value)
    return new


def next_variant(log, blocked=None):
    """Propose the next spec to render, or None when there is nothing rated to build on or nothing left to try.

    `blocked` = {run id: reason} from feedback.blocked_runs: renders with a rejection or a structural complaint.
    They are never the base, so a numeric nudge cannot stand in for the structural revision they need.

    Returns (spec, change) where change names the base render, the one parameter changed, and why.
    """
    h = history(log)
    # Pete's score decides. Between renders he scored the same, the local listening scorer's "content
    # enjoyment" breaks the tie (the axis that separated the one pair he had judged when it was calibrated),
    # then the most recent render.
    rated = [(v["score"], (v.get("listen") or {}).get(TIE_BREAK_AXIS, 0.0), v["order"], k)
             for k, v in h.items() if v["passed"] and v["score"] is not None and k not in (blocked or {})]
    if not rated:
        return None
    base_id = max(rated)[-1]
    base = h[base_id]["spec"]
    tunables = base.get("tunables", {})
    # Compare settings, not run ids: a run id also covers source audio and code, so the same settings can have
    # been rendered under several ids.
    tried = {spec_id(v["spec"]) for v in h.values()}

    def step_for(param):
        lo, hi = tunables[param]
        return (hi - lo) / STEPS

    def propose(param, sign, reason):
        lo, hi = tunables[param]
        v0 = _get(base, param)
        v = round(min(hi, max(lo, v0 + sign * step_for(param))), 3)
        if v == v0:
            return None
        new = _with(base, param, v)
        if spec_id(new) in tried:
            return None
        return new, {"base": base_id, "param": param, "from": v0, "to": v, "reason": reason}

    # 1. If a lower-rated render differs from the base in exactly one tunable, Pete has already shown which way
    #    he prefers that setting. Keep going that way first.
    for other_id, other in h.items():
        if other_id == base_id or other["score"] is None or other["score"] >= h[base_id]["score"]:
            continue
        for param in tunables:
            try:
                theirs, ours = _get(other["spec"], param), _get(base, param)
            except KeyError:
                continue
            if theirs != ours and spec_id(_with(other["spec"], param, ours)) == spec_id(base):
                out = propose(param, 1 if ours > theirs else -1,
                              f"render {other_id} had {param}={theirs} and scored lower, so keep moving the same way")
                if out:
                    return out
    # 2. Otherwise explore: one step up, then one step down, for each tunable in the order the spec lists them.
    for param in tunables:
        for sign in (1, -1):
            out = propose(param, sign, f"untried value of {param}, one step {'up' if sign > 0 else 'down'} from the best-rated render")
            if out:
                return out
    return None


def rated_pairs(log):
    """Every two renders Pete scored differently, as (preferred id, rejected id). This is the evidence a
    listening scorer is checked against: see automix_listen.agreement."""
    scored = [(k, v["score"]) for k, v in history(log).items() if v["score"] is not None]
    return [(a, b) for a, sa in scored for b, sb in scored if sa > sb]


def open_notes(log):
    """Notes on renders, newest last, for a person or agent to act on (code does not interpret them)."""
    return [(k, v["score"], n) for k, v in sorted(history(log).items(), key=lambda kv: kv[1]["order"]) for n in v["notes"]]
