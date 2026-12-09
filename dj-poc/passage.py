"""Is this passage safe to use, and where are its real boundaries? (DJ Lab Phase 3a timing, 3b phrases.)

Why this exists: the failures Pete heard were alignment failures that no level meter shows.
  - Al Green x The xx v1 ("two separate recordings"): the vocal was warped onto a beat grid that is broken for
    the first ~37 s of The xx "Intro". Nothing said the grid was unreliable there.
  - We Coming ("higher love was cut awkwardly", "the cut over ... is not natural"): sung lines were cut in the
    middle, because cuts came from pauses, not from the words.
  - We Coming: a "closing line" held 2.6 s of speech and then 8 s of nothing.

What each check returns is evidence with a verdict and the reasons for it. An unreliable passage is reported as
unreliable; nothing here invents confidence or fills a gap with a default. Silence alone never defines a
boundary: without words, a cut is "unverified".

  timing(beats, downbeats, t0, t1, target_bpm)   local tempo, half/double readings, jitter, drift, meter
  check_cut(lines, start, end)                    does a cut split a line (or cut its tail)?
  complete(lines, start, end)                     the smallest cut holding whole lines plus their tails
  dead_air(words, start, end)                     stretches inside a speech slot with no words
  pickup(t, downbeats, beat_s)                    how many beats before its downbeat a line starts
  transcript_confidence(payload)                  0-1 from faster-whisper probabilities or Scribe logprobs

Usage (DJ env python):
  python passage.py timing "D:/Music/The xx - Intro.mp3" 0 37 [--bpm 100]     # beats from the music catalog
  python passage.py check <spec.json> [...]       # every placed line and every beat-locked span of a spec
  python passage.py lead <run folder> [...]       # rendered lanes: is the music covering or rivalling the voice?
  python passage.py harmony <A> <A start s> <A bar s> <B> <B start s> <B bar s> <bars> [--shift st]
  python passage.py find-bed <spec.json> [--source bed] [--max-shift 2] [--top 10] [--no-grid]
                             [--write <new spec.json> [--pick N]]   # where in the bed recording the voice fits
"""
import json
import math
import sys
from pathlib import Path

import numpy as np

import automix_words as aw

# A beat interval this far from the passage's median is a missed, extra or misplaced beat.
STRAY_INTERVAL = 0.35
# Beat-interval spread above this is not a steady grid (steady live drums measured 0.017-0.025).
MAX_IBI_CV = 0.08
MIN_BEATS = 8
# Tempo change from the first to the last quarter of a passage worth a warning: one constant grid will drift.
DRIFT_WARN_PCT = 2.0
# A stretch larger than this to reach the target tempo is audible on most material.
STRETCH_WARN_PCT = 8.0
MIN_METER_CONSISTENCY = 0.8
# A tail may stop this far before the next words, so the next line's first consonant is not caught (the same
# margin automix_draft.resolve_pins leaves after a placed line).
TAIL_MARGIN = 0.15
# Tail a cut must keep after its last word, when the next words allow: a sung line's held note and decay (the
# "cut awkwardly" fix gave each sung cut up to 1.5 s), a spoken line's short room tail.
SUNG_TAIL_S = 1.5
SPEECH_TAIL_S = 0.3


# ---------------------------------------------------------------- timing
def _meter(beats, downbeats, med):
    """Beats per bar from the downbeats inside the passage, and how consistently bars have that length."""
    tol = 0.25 * med
    counts = []
    for a, b in zip(downbeats[:-1], downbeats[1:]):
        counts.append(int(np.sum((beats >= a - tol) & (beats < b - tol))))
    if len(counts) < 3:
        return {"beats_per_bar": None, "consistency": None, "bars": len(counts)}
    vals, n = np.unique(counts, return_counts=True)
    return {"beats_per_bar": int(vals[np.argmax(n)]), "consistency": round(float(n.max() / n.sum()), 3), "bars": len(counts)}


def timing(beats, downbeats, t0, t1, target_bpm=None):
    """Timing evidence for the passage [t0, t1] of one recording, from its tracked beats and downbeats."""
    b = np.asarray([x for x in beats if t0 <= x <= t1], dtype=float)
    d = np.asarray([x for x in downbeats if t0 <= x <= t1], dtype=float)
    out = {"span": [t0, t1], "beats": int(len(b)), "bpm": None, "reading": None, "readings": [], "ibi_cv": None,
           "max_dev_ms": None, "drift_pct": None, "meter": None, "reasons": [], "warnings": []}
    if len(b) < MIN_BEATS:
        out["reasons"].append(f"only {len(b)} beats tracked in {t1 - t0:.1f} s: not enough to measure tempo")
        out["reliable"] = False
        return out
    ibi = np.diff(b)
    med = float(np.median(ibi))
    bpm = 60.0 / med
    cv = float(ibi.std() / ibi.mean())
    stray = int(np.sum(np.abs(ibi - med) > STRAY_INTERVAL * med))
    # Start-to-end tempo change from a straight-line fit of interval against beat number (quarter medians
    # understate a steady ramp: they read 120 -> 126 BPM as +3.8%).
    slope, icpt = np.polyfit(np.arange(len(ibi)), ibi, 1)
    drift = (icpt / (icpt + slope * (len(ibi) - 1)) - 1.0) * 100.0
    out.update(bpm=round(bpm, 3), ibi_cv=round(cv, 3), max_dev_ms=round(float(np.max(np.abs(ibi - med))) * 1000, 1),
               drift_pct=round(drift, 2))
    if cv > MAX_IBI_CV or stray:
        out["reasons"].append(f"beats are irregular here (interval spread {cv:.3f}, {stray} intervals off by more than "
                              f"{STRAY_INTERVAL:.0%}): the tracker did not find a steady grid in this span")
    if abs(drift) > DRIFT_WARN_PCT:
        out["warnings"].append(f"tempo drifts {drift:+.1f}% from start to end: follow a tempo map, not one constant grid")

    readings = [{"name": n, "bpm": round(bpm * f, 3)} for n, f in (("half", 0.5), ("as tracked", 1.0), ("double", 2.0))]
    if target_bpm:
        for r in readings:
            r["stretch_pct"] = round((target_bpm / r["bpm"] - 1.0) * 100.0, 2)
        out["reading"] = min(readings, key=lambda r: abs(math.log(target_bpm / r["bpm"])))
        if abs(out["reading"]["stretch_pct"]) > STRETCH_WARN_PCT:
            out["warnings"].append(f"reaching {target_bpm} BPM needs a {out['reading']['stretch_pct']:+.1f}% stretch")
    else:
        out["reading"] = readings[1]
    out["readings"] = readings

    out["meter"] = m = _meter(b, d, med)
    if m["beats_per_bar"] is None:
        out["reasons"].append(f"only {len(d)} downbeats in this span: the meter and bar phase cannot be checked")
    elif m["consistency"] < MIN_METER_CONSISTENCY:
        out["reasons"].append(f"meter is inconsistent: only {m['consistency']:.0%} of bars have {m['beats_per_bar']} beats")
    out["reliable"] = not out["reasons"]
    return out


# ---------------------------------------------------------------- phrases
def check_cut(lines, start, end, tail_s=None, tol=0.05):
    """Problems with cutting a voice at [start, end], judged by its transcript lines. `tail_s`: also require the
    decay after the last word, up to this long or until the next words. Without lines the cut is unverified."""
    if lines is None:
        return {"status": "unverified", "issues": [], "lines": [],
                "reason": "no transcript: boundaries found from silence alone are not trusted"}
    issues, inside = [], []
    for i, ln in enumerate(lines):
        a, b = ln["start"], ln["end"]
        if a + tol < start < b - tol:
            issues.append(f"catches the last {b - start:.2f} s of the line {a:.2f}-{b:.2f}" if b - start < start - a
                          else f"starts {start - a:.2f} s into the line {a:.2f}-{b:.2f}")
        if a + tol < end < b - tol:
            issues.append(f"catches the first {end - a:.2f} s of the line {a:.2f}-{b:.2f}" if end - a < b - end
                          else f"ends {b - end:.2f} s before the end of the line {a:.2f}-{b:.2f}")
        if start - tol <= a and b <= end + tol:
            inside.append(ln)
            if tail_s and (i + 1 == len(lines) or lines[i + 1]["start"] >= end - tol):     # the last line in the cut
                nxt = lines[i + 1]["start"] if i + 1 < len(lines) else math.inf
                need = min(b + tail_s, nxt - TAIL_MARGIN)
                if end < need - tol:
                    issues.append(f"cuts the tail of the line ending {b:.2f}: {need - end:.2f} s more is available before the next words")
    if not inside and not issues:
        issues.append("holds no words")
    return {"status": "issues" if issues else "ok", "issues": issues, "lines": inside}


def complete(lines, start, end, tail_s=1.5, gap_s=0.05):
    """The smallest cut around [start, end] that holds whole lines, plus each last line's tail (up to `tail_s`,
    stopping `gap_s` before the next words)."""
    touched = [ln for ln in lines if ln["end"] > start and ln["start"] < end]
    if not touched:
        return {"start": start, "end": end, "added_before": 0.0, "added_after": 0.0, "lines": []}
    s = min(start, touched[0]["start"])
    e = max(end, touched[-1]["end"])
    later = [ln["start"] for ln in lines if ln["start"] >= touched[-1]["end"]]
    e = max(e, min(touched[-1]["end"] + tail_s, (later[0] - gap_s) if later else math.inf))
    return {"start": round(s, 3), "end": round(e, 3), "added_before": round(start - s, 3), "added_after": round(e - end, 3),
            "lines": touched}


def dead_air(words, start, end, max_gap=3.0):
    """Stretches longer than `max_gap` inside [start, end] with no words (a speech slot that runs on empty)."""
    ws = sorted((w["start"], w["end"]) for w in words if w.get("type", "word") == "word" and w["end"] > start and w["start"] < end)
    edges = [start] + [x for w in ws for x in w] + [end]
    gaps = []
    for a, b in zip(edges[0::2], edges[1::2]):
        if b - a > max_gap:
            gaps.append({"from": round(a, 2), "to": round(b, 2), "seconds": round(b - a, 2)})
    return gaps


def pickup(t, downbeats, beat_s, tol=0.02):
    """The downbeat a line leads into, and how many beats before it the line starts (0 = on the downbeat)."""
    nxt = [d for d in downbeats if d >= t - tol]
    if not nxt:
        return {"downbeat": None, "pickup_beats": None}
    d = nxt[0]
    return {"downbeat": d, "pickup_beats": round(max(0.0, d - t) / beat_s, 3)}


def transcript_confidence(payload):
    """Mean word confidence, 0-1: faster-whisper gives probabilities, Scribe gives log-probabilities. Sung words
    score lower than speech, so a low value means 'check the words', not 'wrong'."""
    words = [w for w in payload.get("words", []) if w.get("type", "word") == "word"]
    probs = [w["probability"] for w in words if "probability" in w]
    if probs:
        return round(float(np.mean(probs)), 4)
    lps = [w["logprob"] for w in words if "logprob" in w]
    return round(float(math.exp(np.mean(lps))), 4) if lps else None


# ---------------------------------------------------------------- harmony (3c)
# How harsh two pitch classes sound together, by interval class: minor second, tritone, major second. Thirds,
# fourths and fifths count as consonant. A heuristic over chroma, not a chord transcription. The major-second
# weight was set on real audio (The xx "Intro" against itself, 2026-12-01): at 0.4 a copy two semitones off
# passed as compatible (3 of 16 bars clashing, the Al Green x The xx situation); at 0.7 it fails (11 of 16)
# while in-step, corrected-shift and up-a-fourth copies still pass. One song: provisional until checked on more.
IC_DISSONANCE = {1: 1.0, 6: 0.8, 2: 0.7}
DISSONANT_BAR = 0.15          # a bar scoring above this sounds like two different chords at once
CLASH_SHARE = 0.25            # a quarter of the judged bars clashing makes the overlap incompatible
TONES = 3                     # strongest pitch classes per bar: roughly the chord, ignoring passing notes


def _tones(v):
    v = np.asarray(v, dtype=float)
    if v.sum() < 1e-3:
        return None
    idx = np.argsort(v)[-TONES:]
    return {int(p): float(v[p] / v[idx].sum()) for p in idx if v[p] > 0}


def _dissonance(ta, tb):
    num = den = 0.0
    for a, wa in ta.items():
        for b, wb in tb.items():
            d = abs(a - b) % 12
            num += wa * wb * IC_DISSONANCE.get(min(d, 12 - d), 0.0)
            den += wa * wb
    return num / den if den else 0.0


def harmony(bars_a, bars_b, shift_b=0):
    """Bar-by-bar harmonic fit of two passages played together: per-bar 12-bin chroma for each (bar k of A
    sounds with bar k of B), with B moved by `shift_b` semitones as the mix plans to. Same key is not enough:
    two passages in one key whose chords move at different times still clash, bar after bar."""
    rows, judged, clash = [], 0, []
    for k, (a, b) in enumerate(zip(bars_a, bars_b)):
        ta, tb = _tones(a), _tones(np.roll(np.asarray(b, dtype=float), shift_b))
        if ta is None or tb is None:
            rows.append({"bar": k, "dissonance": None})
            continue
        judged += 1
        # Only the dissonance that sounding both adds: a bar's own seconds (sus chords, passing notes) are part
        # of that passage already and would otherwise count against any partner, including itself.
        d = max(0.0, _dissonance(ta, tb) - (_dissonance(ta, ta) + _dissonance(tb, tb)) / 2)
        rows.append({"bar": k, "dissonance": round(d, 3), "a": sorted(ta), "b": sorted(tb)})
        if d > DISSONANT_BAR:
            clash.append(k)
    out = {"shift_b": shift_b, "bars": rows, "judged_bars": judged, "clashing_bars": clash, "reasons": []}
    if judged < 2:
        out["compatible"] = None
        out["reasons"].append(f"only {judged} bar(s) with harmony on both sides: too little to judge")
        return out
    share = len(clash) / judged
    out["share"] = round(share, 3)
    out["compatible"] = share < CLASH_SHARE
    if not out["compatible"]:
        out["reasons"].append(f"{len(clash)} of {judged} bars clash (bars {', '.join(map(str, clash[:12]))}): "
                              "the chords move at different times or in different keys")
    return out


def bar_chroma(path, start_s, bar_s, bars, sr=22050):
    """Mean CQT chroma of each bar of a passage, read from the audio (librosa, as the rest of the analysis)."""
    import librosa
    y, _ = librosa.load(path, sr=sr, mono=True, offset=max(0.0, start_s), duration=bar_s * bars + 0.1)
    hop = 512
    ch = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=hop)
    per = bar_s * sr / hop
    return [ch[:, int(k * per):max(int(k * per) + 1, int((k + 1) * per))].mean(axis=1) for k in range(bars)]


def _audio_cache():
    import librosa
    cache = {}

    def chroma_at(file, t0, dur, sr=22050):
        """Chroma of one window of a file (the file is decoded once per check). A path an old spec names that
        no longer exists is followed to the same audio by content (recordings.resolve), never by name."""
        if file not in cache:
            live = file
            if not Path(file).is_file():
                import recordings
                live = recordings.resolve(recordings.default_db(), str(file))["path"]
            cache[file] = librosa.load(live, sr=sr, mono=True)[0]
        y = cache[file][max(0, int(t0 * sr)): max(0, int((t0 + dur) * sr))]
        if len(y) < sr // 4 or float(np.mean(y ** 2)) < 1e-9:
            return np.zeros(12)
        return librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=512).mean(axis=1)
    return chroma_at


def overlap_harmony(spec):
    """The sung line against the harmony actually under it, bar by bar of the mix.

    For every whole mix bar a vocal slot plays, the vocal's chroma (from its own timeline, at its stretch) is
    compared with the summed chroma of the harmonic sources playing that bar (anything but drums), each moved by
    its planned `pitch_st`. Bars are grouped by what is under the voice: "bed" (verses) or "drop" (hooks over the
    drop song). Returns {group: harmony() result + "mix_bars"}; a group with too few bars is reported unknown."""
    chroma_at = _audio_cache()
    groups = {}
    for b in _sung_bars(spec, chroma_at):
        music, label = np.zeros(12), None
        for k, t, dur, st in b["parts"]:
            music += np.roll(chroma_at(spec["sources"][k]["file"], t, dur), st)
            label = "drop" if k.startswith("drop") else (label or "bed")
        if label:
            g = groups.setdefault(label, {"voice": [], "music": [], "mix_bars": []})
            g["voice"].append(b["voice"])
            g["music"].append(music)
            g["mix_bars"].append(b["mix_bar"])
    return _group_results(groups)


def _group_results(groups):
    out = {}
    for label, g in groups.items():
        res = harmony(g["voice"], g["music"])
        for row in res["bars"]:
            row["mix_bar"] = g["mix_bars"][row["bar"]]
        res["clashing_bars"] = [g["mix_bars"][k] for k in res["clashing_bars"]]
        res["reasons"] = [x.replace("bars clash (bars", "mix bars clash (bars") for x in res["reasons"]]
        out[label] = res
    return out


def _sung_bars(spec, chroma_at):
    """Every mix bar a (non-distant) vocal line sings at least a beat of: the voice's chroma over the sung span and
    the harmonic parts sounding under it, as (source key, source time s, duration s, planned shift st). Shared by
    overlap_harmony (the planned spec) and find_bed (the same voice against other stretches of a bed)."""
    bpb = spec.get("beats_per_bar", 4)
    mix_bar = 60.0 / spec["bpm"] * bpb
    src = spec["sources"]
    vox = src[spec["vocal"]["source"]]
    r = vox["beat_s"] / (60.0 / spec["bpm"]) if "beat_s" in vox else 1.0     # vocal seconds per mix second
    harmonic = [e for e in spec.get("beds", []) if any("drums" not in k for k in e["sources"])]
    out = []
    for slot in spec["vocal"]["slots"]:
        if slot.get("distant"):                                # a far-off tease is not heard as a lead over the chords
            continue
        t_mix0 = (slot["at_bar"] + slot.get("offset_beats", 0.0) / bpb) * mix_bar
        t_mix1 = t_mix0 + (slot["end"] - slot["start"]) / r
        # Judge the sung part of every bar the line touches (a line rarely fills whole bars: lines start on
        # pickups and end mid-bar), when at least one beat of it is sung; the music is read over the same span.
        for m in range(int(math.floor(t_mix0 / mix_bar)), int(math.ceil(t_mix1 / mix_bar))):
            w0, w1 = max(t_mix0, m * mix_bar), min(t_mix1, (m + 1) * mix_bar)
            if w1 - w0 < mix_bar / bpb:
                continue
            frac0, frac = (w0 - m * mix_bar) / mix_bar, (w1 - w0) / mix_bar
            voice = chroma_at(vox["file"], slot["start"] + (w0 - t_mix0) * r, (w1 - w0) * r)
            parts = []
            for e in harmonic:
                if not e["at_bar"] <= m < e["at_bar"] + e["bars"]:
                    continue
                for k in e["sources"]:
                    s = src[k]
                    if "drums" in k or "beat_s" not in s:
                        continue
                    src_bar = s["beat_s"] * bpb
                    t = s["offset_s"] + s["beat_s"] * (s.get("downbeat_index", 0) + bpb * (e["from_bar"] + m - e["at_bar"]))
                    parts.append((k, t + frac0 * src_bar, frac * src_bar, int(round(s.get("pitch_st", 0.0)))))
            out.append({"mix_bar": m, "voice": voice, "parts": parts})
    return out


# ---------------------------------------------------------------- Phase 4: where in the bed does the voice fit?
# Draft-Trio-01 showed two harmony measures disagreeing. The bar-by-bar clash count (vocal against the chords
# under it) passed the Rio Grande bed at +4 st, while the render scorecard's key share (energy on the spec's
# scale) failed the verses at 0.46/0.51. A candidate here must pass both: the scorecard gates renders on key
# share, and the clash count is what heard "chords fight the vocal" (3/5) when the key share alone said 0.79.
KEY_SHARE_MIN = 0.55          # automix_scorecard GATES["key_share_min"]: the floor a verse's harmony must reach
GRID_DRIFT_MS = 40.0          # automix_scorecard's "source grid drift" limit
FIND_MAX_SHIFT = 2            # semitones. Pete heard -5 st as "processed"; the point of searching is a small shift


def _file_chroma(path, sr=22050, hop=512):
    """Raw (unnormalized) CQT chroma and frame power of a whole recording, decoded once. Tuning is estimated over
    the whole file, as the scorecard does for a section."""
    import librosa
    y = librosa.load(path, sr=sr, mono=True)[0]
    raw = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=hop, tuning=librosa.estimate_tuning(y=y, sr=sr), norm=None)
    power = librosa.feature.rms(y=y, hop_length=hop)[0] ** 2
    return raw, power[:raw.shape[1]], hop / sr, len(y) / sr


def find_bed(spec, source="bed", max_shift=FIND_MAX_SHIFT, top=10, grid=True):
    """Rank every whole-bar stretch of `source`'s recording by how well it fits the spec's placed vocal.

    The bed's placements keep their shape (every entry of `source` moves by the same number of source bars, so
    a verse that continues where the intro left off still does); only where they start in the recording and the
    pitch shift (within +-max_shift st) change. Each candidate gets the same bar-by-bar clash count as
    `overlap_harmony` and the bed's key share on the spec's `scale_pcs`. It passes when both pass. Ranked:
    passing first, then the smallest shift, then the fewest clashing bars. With `grid`, the top candidates also
    get the scorecard's constant-grid check on their stretch of the recording; a stretch the spec's grid does not
    hold is demoted (it would drift against the mix).

    Returns {"current": the spec as planned, "candidates": [...], "reasons": [...]}. Listening still decides."""
    bpb = spec.get("beats_per_bar", 4)
    s = spec["sources"][source]
    entries = [e for e in spec.get("beds", []) if source in e.get("sources", [])]
    if not entries:
        raise ValueError(f"no bed entry plays {source!r}")
    if any(e["sources"] != [source] for e in entries):
        raise ValueError(f"{source!r} shares a bed entry with other sources; moving it would move them too")
    path = s["file"]
    if not Path(path).is_file():                                  # an old spec path: follow it by content
        import recordings
        path = recordings.resolve(recordings.default_db(), str(path))["path"]
    raw, power, fs, dur = _file_chroma(path)
    norm = raw / np.maximum(raw.max(axis=0, keepdims=True), 1e-12)   # per-frame max, as chroma_cqt's default norm
    cum = np.concatenate([np.zeros((12, 1)), np.cumsum(raw ** 2, axis=1)], axis=1)
    def t_bar(b):                                                 # source time of the source's bar b, on the spec grid
        return s["offset_s"] + s["beat_s"] * (s.get("downbeat_index", 0) + bpb * b)

    def frame(t):
        return int(np.clip(round(t / fs), 0, raw.shape[1]))

    def window(t, d):
        i0 = frame(t)
        i1 = max(i0 + 1, frame(t + d))
        if i0 >= raw.shape[1] or float(power[i0:i1].mean()) < 1e-9:
            return np.zeros(12)                                   # as chroma_at: silence has no harmony
        return norm[:, i0:i1].mean(axis=1)

    # The voice and everything else under it stay as planned; only this source's windows move.
    chroma_at = _audio_cache()
    bars = []
    for b in _sung_bars(spec, chroma_at):
        mine = [(t, d) for k, t, d, _ in b["parts"] if k == source]
        if mine:
            rest = sum((np.roll(chroma_at(spec["sources"][k]["file"], t, d), st) for k, t, d, st in b["parts"] if k != source),
                       np.zeros(12))
            bars.append((b["mix_bar"], b["voice"], rest, mine))
    if not bars:
        raise ValueError(f"the vocal never sings over {source!r}")
    lo = min(e["from_bar"] for e in entries)
    hi = max(e["from_bar"] + e["bars"] for e in entries)
    ref_bars = [b for lv in spec.get("levels", []) if lv.get("sources") == [source] for b in lv.get("ref_bars", [])]
    bound_lo = min([lo, *ref_bars])
    bound_hi = max([hi, *ref_bars])
    src_bar = s["beat_s"] * bpb
    d_min = math.ceil(-(t_bar(bound_lo)) / src_bar - 1e-9)
    d_max = math.floor((dur - t_bar(bound_hi)) / src_bar + 1e-9)
    scale = spec.get("scale_pcs")

    def key_share(delta, st):
        if not scale:
            return None
        c = np.zeros(12)
        for e in entries:
            c += cum[:, frame(t_bar(e["from_bar"] + delta + e["bars"]))] - cum[:, frame(t_bar(e["from_bar"] + delta))]
        c = np.roll(c, st)
        return round(float(c[list(scale)].sum() / c.sum()), 3) if c.sum() > 0 else None

    def judge(delta, st):
        dt = delta * src_bar
        h = harmony([v for _, v, _, _ in bars],
                    [rest + np.roll(sum((window(t + dt, d) for t, d in mine), np.zeros(12)), st) for _, _, rest, mine in bars])
        ks = key_share(delta, st)
        return {"delta_bars": delta, "shift_st": st, "starts_s": round(t_bar(lo + delta), 2),
                "ends_s": round(t_bar(hi + delta), 2), "judged_bars": h["judged_bars"],
                "clashing_bars": [bars[k][0] for k in h["clashing_bars"]], "share": h.get("share"),
                "compatible": h["compatible"], "key_share": ks,
                "passes": bool(h["compatible"]) and (ks is None or ks >= KEY_SHARE_MIN)}

    current = judge(0, int(round(s.get("pitch_st", 0.0))))
    cands = [judge(dl, st) for dl in range(d_min, d_max + 1) for st in range(-max_shift, max_shift + 1)]
    def rank(c):
        return (not c["passes"], not c.get("grid_ok", True), abs(c["shift_st"]),
                c["share"] if c["share"] is not None else 1.0, -(c["key_share"] or 0.0), abs(c["delta_bars"]))

    cands.sort(key=rank)
    reasons = []
    if grid:
        import automix_scorecard as sc
        import librosa
        checked = cands[:top * 3]
        for c in checked:
            a = max(0.0, c["starts_s"] - 1.0)
            x = librosa.load(path, sr=22050, mono=True, offset=a, duration=c["ends_s"] + 1.0 - a)[0]
            win = sc.grid_drift(x, 22050, s["beat_s"], s["offset_s"] - a, 0.0, len(x) / 22050)
            clear = [w for w in win if w["on_beat"] > 1.15 * w["off_beat"]]      # as automix's preflight
            c["grid_drift_ms"] = max((abs(w["best_shift_ms"]) for w in clear), default=None)
            c["grid_ok"] = c["grid_drift_ms"] is None or c["grid_drift_ms"] <= GRID_DRIFT_MS
        cands = sorted(checked, key=rank) + cands[top * 3:]
    if not any(c["passes"] for c in cands):
        reasons.append(f"no stretch of {Path(path).name} fits the vocal within {max_shift} st: bar clashes or key share "
                       f"below {KEY_SHARE_MIN} everywhere; try another bed recording")
    return {"source": source, "file": path, "max_shift": max_shift, "current": current,
            "candidates": cands[:top], "reasons": reasons}


def apply_bed(spec, cand, source="bed", margin_s=2.0):
    """A copy of `spec` with `source` moved to a find_bed candidate: every bed entry's `from_bar` and every level
    group's `ref_bars` (both counted in the source's own bars) move by the candidate's bars, the pitch shift is
    the candidate's, and the excerpt the renderer decodes covers both the new stretch and any level-reference
    windows (while `check_grid` covers the played stretch). The spec passed in is not changed."""
    new = json.loads(json.dumps(spec))
    dl = cand["delta_bars"]
    for e in new.get("beds", []):
        if source in e.get("sources", []):
            e["from_bar"] += dl
    for lv in new.get("levels", []):
        if lv["sources"] == [source]:
            lv["ref_bars"] = [b + dl for b in lv["ref_bars"]]
    s = new["sources"][source]
    s["pitch_st"] = float(cand["shift_st"])
    bpb = new.get("beats_per_bar", 4)
    ref_times = [s.get("offset_s", 0.0) + s["beat_s"] * (s.get("downbeat_index", 0) + bpb * b)
                 for lv in new.get("levels", []) if source in lv.get("sources", [])
                 for b in lv.get("ref_bars", [])]
    ex_lo = min([cand["starts_s"], *ref_times])
    ex_hi = max([cand["ends_s"], *ref_times])
    s["excerpt"] = [round(max(0.0, ex_lo - margin_s), 2), round(ex_hi + margin_s, 2)]
    s["check_grid"] = [round(max(0.0, cand["starts_s"] - margin_s), 2), round(cand["ends_s"] + margin_s, 2)]
    return new


# ---------------------------------------------------------------- pickups per slot
PICKUP_TOLERANCE_BEATS = 0.25     # a source downbeat landing further than this from a mix bar line is misplaced


def slot_pickups(spec, beats_for=None):
    """For a beat-locked vocal: the source downbeat each placed line leads into (lines often start on a pickup,
    a beat or two early) and whether that downbeat lands on a mix bar line. The downbeats come from the original
    song's tracked beats (the separated voice shares its timeline)."""
    block = spec["vocal"]
    vox = spec["sources"][block["source"]]
    if "beat_s" not in vox:
        return {"status": "not beat-locked", "slots": []}
    try:
        _, downbeats, label = (beats_for or _beats_from_catalog)(_original_for(block["source"], spec))
    except LookupError as e:
        return {"status": "unknown", "reason": str(e), "slots": []}
    bpb = spec.get("beats_per_bar", 4)
    mix_beat = 60.0 / spec["bpm"]
    r = vox["beat_s"] / mix_beat
    rows = []
    for s in block["slots"]:
        p = pickup(s["start"], downbeats, vox["beat_s"])
        row = {"at_bar": s["at_bar"], "start": s["start"], "downbeat": p["downbeat"], "pickup_beats": p["pickup_beats"], "issues": []}
        if p["downbeat"] is not None:
            t_mix0 = (s["at_bar"] + s.get("offset_beats", 0.0) / bpb) * bpb * mix_beat
            x = ((t_mix0 + (p["downbeat"] - s["start"]) / r) / mix_beat) % bpb
            dev = min(x, bpb - x)
            if dev > PICKUP_TOLERANCE_BEATS:
                row["issues"].append(f"the line's downbeat (source {p['downbeat']:.2f} s, after a {p['pickup_beats']:.2f}-beat pickup) "
                                     f"lands {dev:.2f} beat(s) off the mix bar line")
        rows.append(row)
    return {"status": "checked", "from": label, "slots": rows}


# ---------------------------------------------------------------- competing lead (3d)
VOICE_BAND = (300.0, 3400.0)      # where a voice's intelligibility lives
MASK_DB = -3.0                    # music within 3 dB of the voice in that band covers it
MELODY_LEVEL_DB = -6.0            # a moving line quieter than this under the voice is accompaniment, not a rival
SUNG_DBFS = -40.0


HOP = 512


def _band_power(y, sr, band):
    """Power in `band` for every analysis frame (n_fft 2048, hop 512)."""
    import librosa
    S = np.abs(librosa.stft(y, n_fft=2048, hop_length=HOP)) ** 2
    f = librosa.fft_frequencies(sr=sr, n_fft=2048)
    return S[(f >= band[0]) & (f <= band[1])].sum(axis=0)


def _note_starts(y, sr, min_s=0.15):
    """Frames where the music's predominant pitch arrives on a new note and holds it for `min_s`, tracked once
    over the whole lane so a change on a bar line is seen (a held chord yields none)."""
    import librosa
    f0, voiced, _ = librosa.pyin(y, fmin=150, fmax=1200, sr=sr, frame_length=2048, hop_length=HOP)
    notes = np.where(voiced, np.round(librosa.hz_to_midi(np.nan_to_num(f0, nan=1.0))), -1)
    need = max(1, int(round(min_s * sr / HOP)))
    starts, prev, i = [], None, 0
    while i < len(notes):
        j = i
        while j < len(notes) and notes[j] == notes[i]:
            j += 1
        if notes[i] >= 0 and j - i >= need:
            if prev is not None and notes[i] != prev:
                starts.append(i)
            prev = notes[i]
        i = j
    return np.array(starts, dtype=int), len(notes)


def competing_lead(run_dir):
    """Phase 3d, on a rendered run's own lanes (real levels, real processing): while the voice is actually
    singing in each bar, does the music cover it in its range, and does the music move to new notes of its own?
    Only frames where the voice sounds are judged, so music answering between phrases is not counted."""
    import librosa
    run_dir = Path(run_dir)
    bar = json.loads((run_dir / "render_info.json").read_text())["bar_s"]
    sr = 22050
    v = librosa.load(run_dir / "lane-vocals.wav", sr=sr, mono=True)[0]
    m = librosa.load(run_dir / "lane-music.wav", sr=sr, mono=True)[0]
    n_fr = min(len(v), len(m)) // HOP + 1
    rms = librosa.feature.rms(y=v, frame_length=2048, hop_length=HOP)[0]
    active = 20 * np.log10(rms + 1e-12) > SUNG_DBFS
    vp, mp = _band_power(v, sr, VOICE_BAND), _band_power(m, sr, VOICE_BAND)
    starts, n_notes = _note_starts(m, sr)
    n_fr = min(n_fr, len(active), len(vp), len(mp), n_notes)
    is_start = np.zeros(n_fr, dtype=bool)
    is_start[starts[starts < n_fr]] = True
    per_bar = bar * sr / HOP
    rows, masked, melody = [], [], []
    for k in range(int(n_fr // per_bar)):
        fr = slice(int(k * per_bar), int((k + 1) * per_bar))
        act = active[fr]
        if act.sum() < per_bar / 4:                      # less than a beat of singing in this bar
            continue
        rel = float(10 * np.log10(mp[fr][act].sum() + 1e-12) - 10 * np.log10(vp[fr][act].sum() + 1e-12))
        moves = int(is_start[fr][act].sum()) if rel >= MELODY_LEVEL_DB else 0
        rows.append({"bar": k, "music_vs_voice_db": round(rel, 1), "melody_moves": moves})
        if rel >= MASK_DB:
            masked.append(k)
        if moves >= 1:
            melody.append(k)
    n = len(rows)
    reasons = []
    if n and len(masked) / n > 0.25:
        reasons.append(f"in {len(masked)} of {n} sung bars the music is within {-MASK_DB:.0f} dB of the voice in its range while it sings")
    if n and len(melody) / n > 0.25:
        reasons.append(f"in {len(melody)} of {n} sung bars the music moves to new notes of its own near the voice's level while it sings")
    return {"sung_bars": n, "masked_bars": masked, "melody_bars": melody, "clear": bool(n) and not reasons,
            "reasons": reasons, "bars": rows}


# ---------------------------------------------------------------- whole specs
def check_slots(lines, slots, words=None, tail_s=1.5, max_gap=3.0, pads=(0.0, 0.0)):
    """Every placed line of one voice: the cut it really makes (start - pad_before, end + pad_after, with `pads`
    as the renderer's defaults when a slot sets none), whether it splits a line or its tail, and, given raw words,
    any dead air inside it."""
    out = []
    for i, s in enumerate(slots):
        a, b = s["start"] - s.get("pad_before_s", pads[0]), s["end"] + s.get("pad_after_s", pads[1])
        r = check_cut(lines, a, b, tail_s=tail_s)
        gaps = dead_air(words, s["start"], s["end"], max_gap) if words is not None else []
        out.append({"slot": i, "at_bar": s.get("at_bar"), "cut": [round(a, 2), round(b, 2)], "status": r["status"],
                    "issues": r["issues"] + [f"{g['seconds']} s with no words ({g['from']}-{g['to']})" for g in gaps],
                    "reason": r.get("reason")})
    return out


def _transcript(words_dirs, file):
    for d in words_dirs:
        f = d / "transcripts" / f"{Path(file).stem}.json"
        if f.is_file():
            return json.loads(f.read_text(encoding="utf-8"))
    return None


def _original_for(key, spec):
    """The library recording a spec source came from: the source itself, or what draft separated it from."""
    drafted = (spec.get("notes") or {}).get("drafted_from") or {}
    role = "vocal" if key in ("vox", "vocal") else "drop" if key.startswith("drop") else key
    return drafted.get(role) or spec["sources"][key]["file"]


def check_spec(spec_path, beats_for=None):
    """Phrase and timing checks for every voice and every beat-locked source a spec uses.
    `beats_for(file) -> (beats, downbeats, label)` supplies tracked beats (default: the music catalog)."""
    import automix                      # pad defaults live with the renderer that applies them
    spec_path = Path(spec_path)
    spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    # A run's spec sits in <job>/runs/<id>/ and old specs name a job folder that has since moved: look there too.
    dirs = [Path(spec.get("out_dir") or spec_path.parent) / "words"] + [p / "words" for p in list(spec_path.parents)[:3]]
    report = {"spec": str(spec_path), "voices": {}, "timing": [], "problems": 0}
    for voice in ("vocal", "speech", "speech2"):
        block = spec.get(voice)
        if not isinstance(block, dict) or not block.get("slots"):
            continue
        speech = voice.startswith("speech")
        # The cut the renderer really makes: its default pads unless the voice or the slot sets its own. A sung
        # line needs its held note's decay; a spoken one only a short room tail.
        cfg = {**(automix.SPEECH_DEFAULTS if speech else automix.VOCAL_DEFAULTS), **block}
        # A slot may name its own source (two speakers in one speech part): judge it by that voice's words.
        by_source = {}
        for slot in block["slots"]:
            by_source.setdefault(slot.get("source", block["source"]), []).append(slot)
        for src, slots in by_source.items():
            file = spec["sources"][src]["file"]
            # The separated voice and the song it came from share one timeline, so a transcript of either will
            # do (draft looks both up the same way).
            payload = _transcript(dirs, file) or _transcript(dirs, _original_for(src, spec))
            lines = aw.sentences(payload) if payload else None
            words = payload["words"] if payload and speech else None
            rows = check_slots(lines, slots, words=words, tail_s=SPEECH_TAIL_S if speech else SUNG_TAIL_S,
                               pads=(cfg["pad_before_s"], cfg["pad_after_s"]))
            report["voices"][voice if src == block["source"] else f"{voice} ({src})"] = {
                "file": file, "transcript": payload is not None,
                "confidence": transcript_confidence(payload) if payload else None, "slots": rows}
            report["problems"] += sum(bool(r["issues"]) or r["status"] == "unverified" for r in rows)
    bpb = spec.get("beats_per_bar", 4)
    beats_for = beats_for or _beats_from_catalog
    for k, entry in enumerate(spec.get("beds", [])):
        for key in entry["sources"]:
            s = spec["sources"][key]
            if "beat_s" not in s:
                continue
            first = s["offset_s"] + s["beat_s"] * (s.get("downbeat_index", 0) + bpb * entry["from_bar"])
            t0, t1 = first, first + s["beat_s"] * bpb * entry["bars"]
            try:
                beats, downbeats, label = beats_for(_original_for(key, spec))
            except LookupError as e:
                report["timing"].append({"bed": k, "source": key, "span": [round(t0, 2), round(t1, 2)], "reliable": None, "reasons": [str(e)]})
                report["problems"] += 1
                continue
            t = timing(beats, downbeats, t0, t1, target_bpm=60.0 / s["beat_s"])
            meter = t["meter"] or {}
            measured = meter.get("beats_per_bar")
            if measured and measured != bpb and (meter.get("consistency") or 0) >= MIN_METER_CONSISTENCY:
                # The renderer advances bars by the spec's beats per bar: another meter drifts off the downbeats.
                t["reasons"].append(f"the source's bars have {measured} beats here; the spec counts {bpb} per bar")
                t["reliable"] = False
            off = t["reading"]["stretch_pct"] if t["reading"] and "stretch_pct" in t["reading"] else None
            if off is not None and abs(off) > 1.0:
                t["reasons"].append(f"the spec's grid ({60 / s['beat_s']:.2f} BPM) disagrees with the tracked beats by {off:+.1f}%")
                t["reliable"] = False
            report["timing"].append({"bed": k, "source": key, "from": label, "span": [round(t0, 2), round(t1, 2)],
                                     "bpm": t["bpm"], "reliable": t["reliable"], "reasons": t["reasons"], "warnings": t["warnings"]})
            report["problems"] += not t["reliable"]
    if spec.get("vocal", {}).get("slots") and any("beat_s" in s for s in spec["sources"].values()):
        try:
            report["harmony"] = {g: {k: r[k] for k in ("compatible", "clashing_bars", "judged_bars", "reasons")}
                                 for g, r in overlap_harmony(spec).items()}
        except LookupError as e:                         # a source file cannot be found by content
            report["harmony"] = {"all": {"compatible": None, "clashing_bars": [], "judged_bars": 0, "reasons": [str(e)]}}
        report["problems"] += sum(h["compatible"] is not True for h in report["harmony"].values())
    if spec.get("vocal", {}).get("slots"):
        report["pickups"] = slot_pickups(spec, beats_for=beats_for if beats_for is not _beats_from_catalog else None)
        report["problems"] += sum(bool(r["issues"]) for r in report["pickups"]["slots"])
    if (spec_path.parent / "lane-vocals.wav").is_file() and (spec_path.parent / "render_info.json").is_file():
        report["lead"] = competing_lead(spec_path.parent)        # a rendered run: judge its real levels
        report["problems"] += not report["lead"]["clear"] and report["lead"]["sung_bars"] > 0
    return report


def _beats_from_catalog(file):
    a, p = _catalog_beats(file)
    return p["beats"], p["downbeats"], f"{a['analyzer']} {a['version'][:24]}"


def format_report(r):
    out = [f"spec: {r['spec']}"]
    for voice, v in r["voices"].items():
        conf = f", word confidence {v['confidence']:.2f}" if v["confidence"] is not None else ""
        out.append(f"{voice}: {Path(v['file']).name} ({'transcript' if v['transcript'] else 'NO transcript'}{conf})")
        for s in v["slots"]:
            mark = "ok" if s["status"] == "ok" and not s["issues"] else s["status"].upper() if s["status"] == "unverified" else "PROBLEM"
            out.append(f"  bar {s['at_bar']} cut {s['cut'][0]}-{s['cut'][1]}: {mark}" + "".join(f"\n      - {i}" for i in s["issues"])
                       + (f"\n      - {s['reason']}" if s.get("reason") else ""))
    seen = set()
    for t in r["timing"]:
        key = (t["source"], tuple(t["span"]))
        if key in seen:
            continue
        seen.add(key)
        mark = "ok" if t["reliable"] else "UNKNOWN" if t["reliable"] is None else "UNRELIABLE"
        out.append(f"timing {t['source']} {t['span'][0]}-{t['span'][1]} s: {mark}" + (f" ({t['bpm']} BPM)" if t.get("bpm") else "")
                   + "".join(f"\n      - {x}" for x in t["reasons"] + t.get("warnings", [])))
    for g, h in r.get("harmony", {}).items():
        mark = "ok" if h["compatible"] else "UNKNOWN" if h["compatible"] is None else "CLASHES"
        out.append(f"harmony, vocal over {g}: {mark} ({len(h['clashing_bars'])} of {h['judged_bars']} sung bars clash)"
                   + "".join(f"\n      - {x}" for x in h["reasons"]))
    pk = r.get("pickups")
    if pk:
        bad = [x for x in pk["slots"] if x["issues"]]
        out.append(f"pickups: {pk['status']}" + (f", {len(bad)} of {len(pk['slots'])} lines land off the bar" if pk["status"] == "checked" else "")
                   + "".join(f"\n      - bar {x['at_bar']}: {x['issues'][0]}" for x in bad)
                   + (f"\n      - {pk['reason']}" if pk.get("reason") else ""))
    ld = r.get("lead")
    if ld:
        out.append(f"competing lead: {'clear' if ld['clear'] else 'PROBLEM'} ({len(ld['masked_bars'])} masked, "
                   f"{len(ld['melody_bars'])} with a rival line, of {ld['sung_bars']} sung bars)" + "".join(f"\n      - {x}" for x in ld["reasons"]))
    out.append(f"{r['problems']} problem(s). Listening decides musical quality; this only checks words, grids, chords and levels.")
    return "\n".join(out)


# ---------------------------------------------------------------- CLI
def _catalog_beats(file):
    """Beats and downbeats for a recording from the music catalog (no re-analysis). Prefers the tracker run
    with the most beats; says which analysis it used."""
    import catalog
    import recordings
    db = recordings.default_db()
    rid = recordings.resolve(db, str(file))["recording"]       # an old path is followed by content, never by name
    best = None
    for a in catalog.analyses(db, rid):
        p = catalog.load_payload(db, a["id"])
        if p.get("beats") and p.get("downbeats") and (best is None or len(p["beats"]) > len(best[1]["beats"])):
            best = (a, p)
    if best is None:
        raise LookupError(f"{file}: no beats in the catalog; run an analysis first")
    return best


def main(argv):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    if len(argv) >= 4 and argv[0] == "timing":
        a, p = _catalog_beats(argv[1])
        target = float(argv[argv.index("--bpm") + 1]) if "--bpm" in argv else None
        t = timing(p["beats"], p["downbeats"], float(argv[2]), float(argv[3]), target_bpm=target)
        print(f"beats from {a['analyzer']} {a['version'][:40]}")
        print(json.dumps(t, indent=1))
        return 0 if t["reliable"] else 1
    if len(argv) >= 8 and argv[0] == "harmony":
        fa, ta, ba, fb_, tb, bb, n = argv[1], float(argv[2]), float(argv[3]), argv[4], float(argv[5]), float(argv[6]), int(argv[7])
        shift = int(argv[argv.index("--shift") + 1]) if "--shift" in argv else 0
        r = harmony(bar_chroma(fa, ta, ba, n), bar_chroma(fb_, tb, bb, n), shift_b=shift)
        names = "C C# D D# E F F# G G# A A# B".split()
        for row in r["bars"]:
            if row["dissonance"] is None:
                print(f"bar {row['bar']:3d}: silent on one side")
            else:
                print(f"bar {row['bar']:3d}: {row['dissonance']:.2f}{' CLASH' if row['dissonance'] > DISSONANT_BAR else ''}"
                      f"  A {'/'.join(names[p] for p in row['a'])}  B {'/'.join(names[p] for p in row['b'])}")
        print("compatible" if r["compatible"] else "UNKNOWN" if r["compatible"] is None else "NOT compatible", *r["reasons"])
        return 0 if r["compatible"] else 1
    if len(argv) >= 2 and argv[0] == "lead":
        worst = 0
        for d in argv[1:]:
            r = competing_lead(d)
            print(f"{d}: {'clear' if r['clear'] else 'PROBLEM'} ({r['sung_bars']} sung bars)", *r["reasons"], sep="\n  ")
            worst = max(worst, 0 if r["clear"] else 1)
        return worst
    if len(argv) >= 2 and argv[0] == "find-bed":
        def opt(name, cast, default):
            return cast(argv[argv.index(name) + 1]) if name in argv else default

        spec = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        source = opt("--source", str, "bed")
        r = find_bed(spec, source=source, max_shift=opt("--max-shift", int, FIND_MAX_SHIFT), top=opt("--top", int, 10),
                     grid="--no-grid" not in argv)

        def line(i, c):
            clash = f"{len(c['clashing_bars'])}/{c['judged_bars']} bars clash"
            grid = f", grid {c['grid_drift_ms']} ms" if c.get("grid_drift_ms") is not None else ""
            return (f"{i:>4} {'PASS' if c['passes'] else 'fail'}  {c['delta_bars']:+4d} bars ({c['starts_s']:.1f}-{c['ends_s']:.1f} s)"
                    f"  {c['shift_st']:+d} st  {clash}, key share {c['key_share']}{grid}")
        print(f"{source}: {r['file']}")
        print(line("now", r["current"]))
        for i, c in enumerate(r["candidates"], 1):
            print(line(i, c))
        for x in r["reasons"]:
            print(x)
        if "--write" in argv:                  # write the chosen candidate as a new spec; never over an existing file
            out = Path(argv[argv.index("--write") + 1])
            if out.exists():
                raise FileExistsError(f"{out} exists; a spec is never overwritten")
            pick = r["candidates"][opt("--pick", int, 1) - 1]
            out.write_text(json.dumps(apply_bed(spec, pick, source=source), indent=2), encoding="utf-8")
            print(f"wrote {out} with candidate {opt('--pick', int, 1)}")
        return 0 if any(c["passes"] for c in r["candidates"]) else 1
    if len(argv) >= 2 and argv[0] == "check":
        worst = 0
        for f in argv[1:]:
            r = check_spec(f)
            print(format_report(r))
            worst = max(worst, 1 if r["problems"] else 0)
        return worst
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
