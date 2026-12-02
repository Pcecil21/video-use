"""automix draft: turn a vocal song, a bed song and a drop song into a render-ready automix spec.

This automates the analysis that was done by hand (about an hour per mix) on 2026-11-29:

  for each song   beat tracker -> a constant tempo grid fitted to the onsets -> the stretch of the song where
                  that grid really holds -> which grid beat is the downbeat -> level per bar, key, tuning
  drop song       its longest loud run of bars is the drop; the 8 bars before it are the build; what follows is
                  the outro. Stems are separated so its own vocal is dropped and its drums are not pitch-shifted.
  bed song        the quietest stretch that is not silence, inside the part where its grid holds
  vocal song      vocal stem -> phrases -> each phrase's position against its own bar line. The loudest phrases
                  go on the drops, the phrase before each of them on the builds, the rest on the verses in order.
  key             the vocal is never pitched; the bed and drop are shifted to the vocal song's key and tuning
  tempo           the drop song sets it, so the drop is never time-stretched

Lessons from that day that are built in: the tracker's raw beats are never used for placement (only as a tempo
prior and a downbeat vote); a grid is only trusted where it measurably holds; phrases are placed one by one and
checked for overlap; nothing is placed on a guess about lyrics (draft cannot read words: check the printed
phrase list, and pass --skip for any line you do not want).

The arrangement is the one shape that has been built and checked so far:
  intro 8 | verse 16 | build 8 | drop | verse 16 | build 8 | drop | outro
"""
import hashlib
import json
import math
import os
import shutil
import subprocess
import time
import warnings
from pathlib import Path

import numpy as np

warnings.filterwarnings("ignore")
import librosa  # noqa: E402
import soundfile as sf  # noqa: E402

import recordings  # noqa: E402

AN_SR = 22050
HOP = 64
DEFAULT_KIT = Path(__file__).with_name("automix_kit_vcsl.json")
_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
NOTE = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


# ------------------------------------------------------------------ tempo grid
def _env(x, sr):
    y = librosa.resample(np.asarray(x, dtype=np.float64), orig_sr=sr, target_sr=AN_SR) if sr != AN_SR else x
    env = librosa.onset.onset_strength(y=y, sr=AN_SR, hop_length=HOP)
    return env, np.arange(len(env)) * HOP / AN_SR


def _score(env, t, period, offset, a=None, b=None):
    a = t[0] if a is None else a
    b = t[-1] if b is None else b
    g = np.arange(offset + period * np.ceil((a - offset) / period), b, period)
    return float(np.interp(g, t, env).mean()) if len(g) else 0.0


def fit_grid(x, sr, bpm_prior, span=0.08, env_t=None):
    """Fit one constant beat grid to the audio's onsets.

    The beat tracker's median tempo was 3.6% off on a real song, so the search covers +-8% around the prior.
    That is narrow enough that it cannot land on half or double tempo. Returns period (s) and offset (s, the
    first grid beat at or after 0)."""
    env, t = env_t if env_t is not None else _env(x, sr)
    best = (-1.0, None, None)
    for bpm in np.arange(bpm_prior * (1 - span), bpm_prior * (1 + span), 0.05):
        per = 60.0 / bpm
        for ph in np.arange(0, 1, 1 / 16):
            s = _score(env, t, per, t[0] + ph * per)
            if s > best[0]:
                best = (s, per, t[0] + ph * per)
    _, per, off = best
    for _ in range(2):                                   # refine tempo and phase together
        cands = [(_score(env, t, 60.0 / (60.0 / per + db), off + do), 60.0 / (60.0 / per + db), off + do)
                 for db in np.arange(-0.06, 0.0601, 0.004) for do in np.arange(-0.03, 0.0301, 0.003)]
        _, per, off = max(cands)
    return {"period": float(per), "offset": float(off % per)}


def steady_region(x, sr, period, offset, window_s=15.0, max_shift=0.030, env_t=None):
    """The longest stretch (start s, end s) where the grid holds: in each window the onsets sit within
    `max_shift` of the grid and are clearly stronger on the beat than off it. One weak window between two good
    ones (a breakdown) does not break the stretch."""
    env, t = env_t if env_t is not None else _env(x, sr)
    good, starts = [], np.arange(t[0], t[-1] - window_s + 1e-6, window_s)
    for a in starts:
        shifts = np.arange(-0.12, 0.1201, 0.004)
        sc = [_score(env, t, period, offset + s, a, a + window_s) for s in shifts]
        best = shifts[int(np.argmax(sc))]
        on, off_ = _score(env, t, period, offset, a, a + window_s), _score(env, t, period, offset + period / 2, a, a + window_s)
        good.append(abs(best) <= max_shift and on > 1.10 * off_)
    for i in range(1, len(good) - 1):                    # bridge a single weak window
        if not good[i] and good[i - 1] and good[i + 1]:
            good[i] = True
    best_run, i = (0, 0), 0
    while i < len(good):
        if good[i]:
            j = i
            while j < len(good) and good[j]:
                j += 1
            if j - i > best_run[1] - best_run[0]:
                best_run = (i, j)
            i = j
        else:
            i += 1
    if best_run == (0, 0):
        return 0.0, 0.0
    return float(starts[best_run[0]]), float(starts[best_run[1] - 1] + window_s)


def downbeat_phase(downbeats, period, offset, beats_per_bar=4):
    """Which grid beat (0-3) the bar starts on, by majority vote of the tracker's downbeats."""
    idx = np.round((np.asarray(downbeats, dtype=float) - offset) / period).astype(int) % beats_per_bar
    return int(np.bincount(idx, minlength=beats_per_bar).argmax())


# ------------------------------------------------------------------ sections
def find_drop(levels, margin_db=3.0):
    """(first bar, end bar) of the longest run of bars within `margin_db` of the song's loudest 8 bars."""
    lv = np.asarray(levels, dtype=float)
    k = min(8, len(lv))
    top = np.convolve(lv, np.ones(k) / k, mode="valid").max()
    loud = lv >= top - margin_db
    best, i = (0, 0), 0
    while i < len(loud):
        if loud[i]:
            j = i
            while j < len(loud) and loud[j]:
                j += 1
            if j - i > best[1] - best[0]:
                best = (i, j)
            i = j
        else:
            i += 1
    return best


def find_second_drop(levels, first_end, need, margin_db=3.0, drum_levels=None, drum_ref_db=None):
    """(first bar, end bar) of a second distinct loud run at least 8 bars after `first_end`, or None.

    When `drum_levels` and `drum_ref_db` are given, bars whose drums sit more than 5 dB below Drop 1's drums
    are excluded so a loud, drumless riser before Drop 2 is not mistaken for the start of the drop."""
    lv = np.asarray(levels, dtype=float)
    if len(lv) < first_end + 8 + need:
        return None
    k = min(8, len(lv))
    top = np.convolve(lv, np.ones(k) / k, mode="valid").max()
    loud = lv >= top - margin_db
    if drum_levels is not None and drum_ref_db is not None and drum_ref_db > -50.0:
        dlv = np.asarray(drum_levels, dtype=float)
        loud = loud & (dlv[:len(lv)] >= drum_ref_db - 5.0)
    best, i = None, int(first_end) + 8
    while i < len(loud):
        if loud[i]:
            j = i
            while j < len(loud) and loud[j]:
                j += 1
            if j - i >= need and (best is None or j - i > best[1] - best[0]):
                best = (i, j)
            i = j
        else:
            i += 1
    return best


def pick_bed(levels, need):
    """Start bar of the quietest `need`-bar window in which every bar is audible (within 30 dB of the song's
    loud level), or None when there is no such window."""
    lv = np.asarray(levels, dtype=float); need = int(math.ceil(need))
    if len(lv) < need:
        return None
    floor = np.percentile(lv, 95) - 30.0
    best = None
    for s in range(0, len(lv) - need + 1):
        w = lv[s:s + need]
        if w.min() > floor and (best is None or w.mean() < best[0] - 1e-9):
            best = (w.mean(), s)
    return None if best is None else int(best[1])


def section_plan(drop_bars, outro_bars, coda_bars=0):
    """The arrangement as named sections with bar ranges. Drops are whole 8-bar blocks: up to 16 the first time,
    up to 24 the second. With `coda_bars`, the mix ends on a quiet coda over the bed instead of the drop song's
    own outro (used when the vocal floats free of the beat and needs somewhere calm to sing its chorus)."""
    whole = (int(drop_bars) // 8) * 8
    if whole < 8:
        raise ValueError(f"the drop song's loud section is only {drop_bars} bars; at least 8 are needed")
    plan = [("intro", "intro", 8), ("verse 1", "verse", 16), ("build 1", "build", 8), ("drop 1", "drop", min(16, whole)),
            ("verse 2", "verse", 16), ("build 2", "build", 8), ("drop 2", "drop", min(24, whole))]
    if coda_bars:
        plan.append(("coda", "outro", int(coda_bars)))
    elif outro_bars >= 4:
        plan.append(("outro", "outro", min(12, int(outro_bars))))
    out, at = [], 0
    for name, kind, n in plan:
        out.append({"name": name, "kind": kind, "bars": [at, at + n]}); at += n
    return out


# ------------------------------------------------------------------ key
def best_shift(src_chroma, scale):
    """Semitones (-6..+6) to shift a song so as much of its harmony as possible falls inside `scale`.

    Scale membership is used, not a note-for-note match of the two songs' loudest notes: two songs in the same
    key often lean on different degrees, and matching those gave a 6-semitone shift where 1 was right. Shifts
    beyond +-3 semitones carry a steeper penalty so a small relative-key shift (e.g. +2 st C minor -> D minor)
    beats a muddy -5 st drop. Ties within 0.015 prefer the smallest shift, then upward over downward."""
    c = np.asarray(src_chroma, dtype=float)
    total = float(c.sum())
    if total <= 0:
        return 0
    pen = lambda s: 0.004 * abs(s) + 0.015 * max(0, abs(s) - 3)
    scores = {s: float(np.roll(c, s)[list(scale)].sum() / total) - pen(s) for s in range(-6, 7)}
    top = max(scores.values())
    return min((s for s in scores if scores[s] >= top - 0.015), key=lambda s: (abs(s), s < 0))


def scale_pcs(tonic, mode):
    steps = [0, 2, 4, 5, 7, 9, 11] if mode == "major" else [0, 2, 3, 5, 7, 8, 10]
    return [(tonic + s) % 12 for s in steps]


def estimate_key(chroma):
    sc = [(float(np.corrcoef(np.roll(p, i), chroma)[0, 1]), i, m) for i in range(12) for p, m in ((_MAJOR, "major"), (_MINOR, "minor"))]
    _, tonic, mode = max(sc)
    return tonic, mode


def note_in_range(pc, lo_hz, hi_hz):
    """Frequency of pitch class `pc` in the octave that falls inside [lo_hz, hi_hz)."""
    f = 440.0 * 2 ** ((pc - 9) / 12)
    while f >= hi_hz:
        f /= 2
    while f < lo_hz:
        f *= 2
    return f


# ------------------------------------------------------------------ vocal phrases
def find_phrases(x, sr, gap_s=0.45, min_s=0.25):
    """Vocal phrases in a (mono) vocal stem: start, end (s) and peak level relative to the stem's loud level."""
    hop = int(sr * 0.01); n = len(x) // hop
    db = 10 * np.log10((np.asarray(x[:n * hop]).reshape(n, hop) ** 2).mean(1) + 1e-12); t = np.arange(n) * hop / sr
    ref = np.percentile(db[db > -100], 97) if np.any(db > -100) else 0.0
    act = db > ref - 26
    runs, i = [], 0
    while i < n:
        if act[i]:
            j = i
            while j < n and act[j]:
                j += 1
            runs.append([t[i], t[j - 1] + 0.01]); i = j
        else:
            i += 1
    merged = []
    for r in runs:
        if merged and r[0] - merged[-1][1] < gap_s:
            merged[-1][1] = r[1]
        else:
            merged.append(r)
    out = []
    for a, b in merged:
        if b - a > min_s:
            out.append({"start": round(float(a), 3), "end": round(float(b), 3), "peak": round(float(db[(t >= a) & (t < b)].max() - ref), 2)})
    return out


def phrase_offset_beats(t, period, offset, phase, beats_per_bar=4):
    """Where a phrase starts relative to its nearest bar line, in beats. A start in the second half of a bar is
    a pickup into the next bar, so it comes back negative."""
    pos = ((t - offset) / period - phase) % beats_per_bar
    return float(pos if pos < beats_per_bar / 2 else pos - beats_per_bar)


def group_lines(phrases, max_s, long_s=None):
    """Join a speaker's short bursts into lines no longer than `max_s`, keeping the pauses between them exactly
    as spoken. A single burst longer than `max_s` stays whole. A line under 1.5 s on its own is a lead-in or a
    tag, so it joins the line after it (or before it) when the result is no longer than `long_s`."""
    lines = []
    for p in phrases:
        if p["end"] - p["start"] < 0.3 or p["peak"] < -12.0:         # clicks, breaths and bleed
            continue
        if lines and p["end"] - lines[-1]["start"] <= max_s:
            lines[-1]["end"] = p["end"]; lines[-1]["peak"] = max(lines[-1]["peak"], p["peak"])
        else:
            lines.append({"start": p["start"], "end": p["end"], "peak": p["peak"]})
    if long_s is None:
        return lines
    out, i = [], 0
    while i < len(lines):
        cur = dict(lines[i])
        if cur["end"] - cur["start"] < 1.5:
            nxt = lines[i + 1] if i + 1 < len(lines) else None
            if nxt and nxt["start"] - cur["end"] < 2.0 and nxt["end"] - cur["start"] <= long_s:
                cur["end"] = nxt["end"]; cur["peak"] = max(cur["peak"], nxt["peak"]); i += 1
            elif out and cur["start"] - out[-1]["end"] < 2.0 and cur["end"] - out[-1]["start"] <= long_s:
                out[-1]["end"] = cur["end"]; i += 1
                continue
            else:
                i += 1
                continue                                             # an isolated blip: not a line
        out.append(cur); i += 1
    return out


def vocal_ratio(mix_beat, vocal_beat, limit=0.15):
    """(time ratio, beat-locked?) for the sung vocal. Within +-15% the vocal is stretched to the mix tempo and
    locked to its bars. Beyond that it is left at its own speed: a ballad sped up 28% sounds wrong, while a held
    sung line that floats over the beat is a normal sound."""
    r = mix_beat / vocal_beat
    return (r, True) if abs(r - 1) <= limit else (1.0, False)


def parse_pins(text):
    """Lines pinned by hand, usually from a transcript: "start-end@bar, ...". A half bar ("@19.5") is two beats
    into bar 19."""
    out = []
    for item in text.split(","):
        item = item.strip()
        distant = item.endswith("~")                                 # "~": heard from far away, quiet
        item = item.rstrip("~")
        sep = "<" if "<" in item else "@"                            # "<bar": the line ENDS half a second before that bar
        span, bar = item.split(sep)
        a, b = (float(x) for x in span.split("-"))
        if b <= a:
            raise ValueError(f"pinned line {item!r} ends before it starts")
        whole = int(float(bar))
        pin = {"at_bar": whole, "start": a, "end": b, "offset_beats": round((float(bar) - whole) * 4, 3)}
        if sep == "<":
            pin["ends_before_bar"] = float(bar)
        if distant:
            pin["distant"] = True
        out.append(pin)
    return out


def resolve_pins(pins, bar_s, beat_s, lines=None, ratio=1.0, pad_caps=(0.35, 1.5), pad_floors=(0.1, 0.3), pad_margins=(0.1, 0.15)):
    """Turn pins into slots: work out where an "ends before bar" line must start, and give each cut the lead-in
    and tail the words around it allow (from the transcript when there is one)."""
    out = []
    for pin in pins:
        s = {k: v for k, v in pin.items() if k != "ends_before_bar"}
        if "ends_before_bar" in pin:
            start_t = pin["ends_before_bar"] * bar_s - 0.5 - (pin["end"] - pin["start"]) * ratio
            s["at_bar"] = int(start_t // bar_s)
            s["offset_beats"] = round((start_t - s["at_bar"] * bar_s) / beat_s, 3)
        if lines:
            import automix_words
            before, after = automix_words.neighbours(lines, pin["start"], pin["end"])
            s["pad_before_s"] = round(min(pad_caps[0], max(pad_floors[0], before - pad_margins[0])), 2)
            s["pad_after_s"] = round(min(pad_caps[1], max(pad_floors[1], after - pad_margins[1])), 2)
        out.append(s)
    return out


def plan_speech(lines, sections, bar_s, exclude=(), second=None, sung_build=False):
    """Put spoken lines on bars: one in the intro, four per verse, one per build, one in the outro, in the order
    they were spoken, starting on the bar line. A long last line (a speech usually ends on its point) is kept
    for the build into the final drop. Nothing is spoken on a drop: the sung hook has those."""
    ok = [l for l in lines if not any(abs(l["start"] - e) < 0.5 for e in exclude)]
    if not ok:
        return []
    sec = {s["name"]: s["bars"] for s in sections}
    fits = lambda l, bars: l["end"] - l["start"] <= bars * bar_s - 0.3
    finale = ok[-1] if not fits(ok[-1], 3.5) and fits(ok[-1], 7.5) else None
    queue = [l for l in ok if l is not finale and fits(l, 3.5)]
    if not queue:
        queue = [l for l in ok if l is not finale]
    slots, i = [], 0
    who = "speech"

    def put(bar, line):
        slots.append({"at_bar": int(bar), "start": line["start"], "end": line["end"], "offset_beats": 0.0, "source": who})

    def nxt():
        nonlocal i
        line = queue[i % len(queue)]; i += 1                         # when the speech runs out, it starts again
        return line

    fresh = lambda: i < len(queue)                                   # is there a line that has not been said yet?
    put(4, nxt())
    for k in range(4):
        put(sec["verse 1"][0] + 4 * k, nxt())
    if fresh() and not sung_build:                                   # builds and outro are not padded with repeats,
        put(sec["build 1"][0], nxt())                                # and nobody talks over a sung build
    if second:                                                       # a second speaker takes verse 2 and the last build
        who = "speech2"
        ok2 = [l for l in second if not any(abs(l["start"] - e) < 0.5 for e in exclude)]
        fin2 = ok2[-1] if ok2 and not fits(ok2[-1], 3.5) and fits(ok2[-1], 7.5) else None
        short2 = [l for l in ok2 if l is not fin2 and fits(l, 3.5)]
        for k, line in enumerate(short2[-4:]):                       # the lines that lead up to their closing one
            put(sec["verse 2"][0] + 4 * k, line)
        if fin2 or len(short2) > 4:
            put(sec["build 2"][0], fin2 or short2[-5])
        return slots
    for k in range(4):
        put(sec["verse 2"][0] + 4 * k, nxt())                        # verse 2 does repeat: a speech's lines bear it
    if finale or fresh():
        put(sec["build 2"][0], finale or nxt())
    if "outro" in sec and fresh():
        put(sec["outro"][0] + 1, nxt())
    return slots


def cut_pads(phrases, start):
    """(lead-in s, tail s) for the phrase beginning at `start`: up to 0.35 s before and 1.5 s after, but never
    into the words of the neighbouring phrase."""
    order = sorted(phrases, key=lambda p: p["start"])
    i = next(k for k, p in enumerate(order) if abs(p["start"] - start) < 1e-6)
    before = order[i]["start"] - order[i - 1]["end"] if i > 0 else 9.0
    after = order[i + 1]["start"] - order[i]["end"] if i + 1 < len(order) else 9.0
    return round(min(0.35, max(0.1, before - 0.1)), 2), round(min(1.5, max(0.3, after - 0.15)), 2)


def plan_float(phrases, sections, bar_s, beat_s, hooks=None, exclude=(), verses=False):
    """Placement for a vocal that is NOT locked to the beat (its tempo is too far from the mix, so it plays at
    its own speed). Putting such a voice on a drop sounded like two recordings, worse still when the drop was
    the first time the singer was heard. So:

      - a short hook line is heard early, far away, so the voice is established;
      - the first hook rises through build 1 and ENDS half a second before the drop lands;
      - nothing is sung on a drop;
      - the coda gets the chorus exactly as it was sung, in one piece when the named hooks fit;
      - with `verses` (no spoken voice in the mix), other lines sit on the verses, where the bed is calm."""
    ok = [p for p in phrases if not any(abs(p["start"] - e) < 0.5 for e in exclude)
          and p["end"] - p["start"] >= 1.5 and p["peak"] > -12.0]
    dur = lambda p: p["end"] - p["start"]
    if hooks:
        H = []
        for t in hooks:
            p = min(phrases, key=lambda q: abs(q["start"] - t))
            if abs(p["start"] - t) > 1.0:
                raise ValueError(f"no sung phrase starts near {t} s; phrase starts are {[p['start'] for p in phrases]}")
            H.append(p)
    else:
        H = sorted([p for p in ok if dur(p) <= 7.0 * bar_s], key=lambda p: -p["peak"])[:3]
    if not H:
        return []
    sec = {s["name"]: s["bars"] for s in sections}
    slots = []

    def put(bar, start, end, offset_beats, **extra):
        pb, _ = cut_pads(phrases, start)
        _, pa = cut_pads(phrases, max((p for p in phrases if p["end"] <= end + 1e-6), key=lambda p: p["end"])["start"])
        slots.append({"at_bar": int(bar), "start": start, "end": end, "offset_beats": round(float(offset_beats), 3),
                      "pad_before_s": pb, "pad_after_s": pa, **extra})

    tease = min(H, key=dur)
    if dur(tease) <= 2.6 * bar_s:                                    # fits before the first spoken or sung line at bar 4
        put(1, tease["start"], tease["end"], 0.0, distant=True)
    lead = H[0]
    if dur(lead) <= 7.0 * bar_s:
        gap = (sec["drop 1"][0] - sec["build 1"][0]) * bar_s - 0.5 - dur(lead)
        put(sec["build 1"][0], lead["start"], lead["end"], gap / beat_s)
    if "coda" in sec:
        room = (sec["coda"][1] - sec["coda"][0] - 1.5) * bar_s
        a, z = min(p["start"] for p in H), max(p["end"] for p in H)
        if z - a <= room:                                            # the whole chorus, uncut
            put(sec["coda"][0] + 1, a, z, 0.0)
        else:
            longest = max((p for p in H if dur(p) <= room), key=dur, default=None)
            if longest:
                put(sec["coda"][0] + 1, longest["start"], longest["end"], 0.0)
    if verses:
        used = {p["start"] for p in H}
        pool = [p for p in ok if p["start"] not in used and dur(p) <= 3.4 * bar_s]
        for name, count in (("verse 1", 3), ("verse 2", 4)):
            for k in range(count):
                if pool:
                    p = pool.pop(0); put(sec[name][0] + 4 * k, p["start"], p["end"], 0.0)
    return sorted(slots, key=lambda s: s["at_bar"])


def plan_vocals(phrases, sections, bar_s, beat_s, ratio, exclude=(), hooks_only=False, hooks=None):
    """Choose which phrase goes on which bar. Loudest three phrases are the hooks (drops); the phrase sung just
    before each hook leads into it (builds); the remaining phrases fill the verses in the order they were sung.
    Every placement is checked against the one before it so no two overlap."""
    # a line is at least 1.5 s long and within 12 dB of the stem's loud level; shorter or quieter bits are breaths and bleed
    ok = [p for p in phrases if not any(abs(p["start"] - e) < 0.5 for e in exclude)
          and p["end"] - p["start"] >= 1.5 and p["peak"] > -12.0]
    dur = lambda p: (p["end"] - p["start"]) * ratio
    if hooks:                                             # hooks named by their start time in the vocal song, in order
        named = []
        for t in hooks:
            p = min(phrases, key=lambda q: abs(q["start"] - t))
            if abs(p["start"] - t) > 1.0:
                raise ValueError(f"no sung phrase starts near {t} s; phrase starts are {[p['start'] for p in phrases]}")
            named.append(p)
        hooks = named
    else:                                                 # otherwise the three loudest: a weak guide when a singer is even
        hooks = sorted([p for p in ok if dur(p) <= 7.4 * bar_s], key=lambda p: -p["peak"])[:3]
    hook_starts = {p["start"] for p in hooks}
    leads = {}
    for h in hooks:
        before = [p for p in ok if p["start"] < h["start"] and p["start"] not in hook_starts and dur(p) <= 7.4 * bar_s]
        if before:
            leads[h["start"]] = before[-1]
    lead_starts = {p["start"] for p in leads.values()}
    pool = [p for p in ok if p["start"] not in hook_starts and p["start"] not in lead_starts and dur(p) <= 3.4 * bar_s]
    sec = {s["name"]: s["bars"] for s in sections}
    slots, last_end = [], -1e9

    def place(bar, p):
        nonlocal last_end
        if p is None:
            return False
        t0 = bar * bar_s + p["offset_beats"] * beat_s
        if t0 < last_end - 0.3:
            return False
        pb, pa = cut_pads(phrases, p["start"])
        slots.append({"at_bar": int(bar), "start": p["start"], "end": p["end"], "offset_beats": round(p["offset_beats"], 3),
                      "pad_before_s": pb, "pad_after_s": pa})
        last_end = t0 + dur(p)
        return True

    def verse(name, count):
        for k in range(count):
            while pool and not place(sec[name][0] + 4 * k, pool.pop(0)):
                pass

    hook = lambda i: hooks[i % len(hooks)] if hooks else None
    if hooks_only:                                        # a spoken voice has the verses and builds
        for name, first in (("drop 1", 0), ("drop 2", 2)):
            for k in range((sec[name][1] - sec[name][0]) // 8):
                place(sec[name][0] + 8 * k, hook(k + first))
        return slots
    verse("verse 1", 3)
    place(sec["build 1"][0], leads.get(hook(0)["start"]) if hooks else None)
    for k in range((sec["drop 1"][1] - sec["drop 1"][0]) // 8):
        place(sec["drop 1"][0] + 8 * k, hook(k))
    verse("verse 2", 4)
    place(sec["build 2"][0], leads.get(hook(2)["start"]) if hooks else None)   # drop 2 opens with hook 2
    for k in range((sec["drop 2"][1] - sec["drop 2"][0]) // 8):
        place(sec["drop 2"][0] + 8 * k, hook(k + 2))
    if "outro" in sec and pool:
        place(sec["outro"][0] + 1, pool[-1])
    return slots


# ------------------------------------------------------------------ heavy steps (replaceable in tests)
def beat_track(path):
    """Beats and downbeats from the Beat This model (slow on CPU; results are cached by `analyze`)."""
    from beat_this.inference import File2Beats
    beats, downbeats = File2Beats(checkpoint_path="final0", device="cpu", dbn=False)(str(path))
    return [float(b) for b in beats], [float(d) for d in downbeats]


def _beat_this_identity():
    from importlib.metadata import version
    return f"beat_this-{version('beat-this')} checkpoint=final0 device=cpu dbn=False"



STEM_NAMES = ("drums", "bass", "other", "vocals")


def _separator_identity():
    """What produced a set of stems: model, library version and every setting that changes the output.
    Changing any of these makes old stems a different artifact, so they are not reused."""
    from importlib.metadata import version
    return (f"torchaudio-{version('torchaudio')} HDEMUCS_HIGH_MUSDB_PLUS segment=12s overlap=1.5s "
            f"input=-3dB/44100Hz/stereo/f32 norm=mono-mean-std")


def _hdemucs(src):
    """The heavy step: Hybrid Demucs on a 44.1 kHz stereo WAV. Returns ({stem name: (n, 2) array}, sample rate)."""
    import torch
    import torchaudio
    model = torchaudio.pipelines.HDEMUCS_HIGH_MUSDB_PLUS.get_model().eval()
    x, sr = sf.read(src, dtype="float32", always_2d=True); mix = torch.from_numpy(x.T)
    ref = mix.mean(0); mean, std = ref.mean(), ref.std()
    mix = (mix - mean) / std
    seg, ov = int(12 * sr), int(1.5 * sr)
    est_all = torch.zeros(len(model.sources), 2, mix.shape[1]); wsum = torch.zeros(mix.shape[1]); start = 0
    with torch.no_grad():
        while start < mix.shape[1]:
            end = min(start + seg, mix.shape[1])
            est = model(mix[None, :, start:end])[0]
            w = torch.ones(end - start)
            if start > 0:
                w[:ov] = torch.linspace(0, 1, ov)
            if end < mix.shape[1]:
                w[-ov:] = torch.linspace(1, 0, ov)
            est_all[:, :, start:end] += est * w; wsum[start:end] += w
            if end == mix.shape[1]:
                break
            start = end - ov
    est_all = est_all / wsum * std + mean
    return {name: stem.T.numpy() for name, stem in zip(model.sources, est_all)}, sr


def _stems_valid(folder, sha, ident):
    """The stems in `folder` if its manifest matches this source and separator and every stem still has the
    hash it was written with; otherwise None."""
    try:
        m = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        if m["source_sha256"] != sha or m["separator"] != ident or set(m["stems"]) != set(STEM_NAMES):
            return None
        out = {n: folder / m["stems"][n]["file"] for n in STEM_NAMES}
        if all(p.is_file() and recordings.file_sha256(p) == m["stems"][n]["sha256"] for n, p in out.items()):
            return out
    except (OSError, ValueError, KeyError):
        pass
    return None


def _to_catalog(what, record):
    """Write what this draft learned into the music catalog (catalog.py), so later jobs find it.

    A failure here prints one warning and the draft carries on: the JSON cache or stem manifest beside the draft
    is already written, and `catalog.py import <folder>` reads it later."""
    try:
        import catalog
        record(catalog, recordings.default_db())
    except Exception as e:                                  # the catalog must never cost Pete a draft
        print(f"warning: catalog not updated for {what}: {type(e).__name__}: {e}")


def _catalog_stems(path, folder):
    m = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))

    def record(catalog, db):
        catalog.register_file(db, path, "seen by automix draft")
        catalog.record_stems(db, m["source_sha256"], m["separator"],
                             {n: (folder / s["file"], s["sha256"]) for n, s in m["stems"].items()}, receipt=str(folder / "manifest.json"))
    _to_catalog(f"stems of {Path(path).name}", record)


def separate(path, tag, work, splitter=None):
    """Split a song into drums / bass / other / vocals, cached by content.

    Stems live in work/stems/<source sha256[:16]>-<separator id[:8]>/ with a manifest of the source hash,
    separator identity and each stem's hash. They are reused only when all of that checks out, so a different
    song drafted into the same job can never pick up the previous song's stems, and stems that an older spec
    points at are never overwritten. A folder that fails the check is kept aside (renamed *.invalid-<time>),
    not deleted. File names keep the `<tag>_<stem>.wav` form so existing transcripts are still found."""
    path = Path(path)
    sha, ident = recordings.file_sha256(path), _separator_identity()
    folder = work / "stems" / f"{sha[:16]}-{hashlib.sha256(ident.encode()).hexdigest()[:8]}"
    found = _stems_valid(folder, sha, ident)
    if found:
        _catalog_stems(path, folder)
        return found
    if folder.exists():
        folder.rename(folder.with_name(f"{folder.name}.invalid-{time.strftime('%Y%m%d-%H%M%S')}"))
    tmp = folder.with_name(folder.name + ".partial")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    src = tmp / "_input_44k.wav"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(path), "-af", "volume=-3dB", "-ar", "44100",
                    "-ac", "2", "-c:a", "pcm_f32le", str(src)], check=True)
    stems, sr = (splitter or _hdemucs)(src)
    src.unlink()
    manifest = {"source": str(path), "source_sha256": sha, "separator": ident, "tag": tag,
                "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "stems": {}}
    for name in STEM_NAMES:
        f = tmp / f"{tag}_{name}.wav"
        sf.write(f, stems[name], sr, subtype="FLOAT")
        manifest["stems"][name] = {"file": f.name, "sha256": recordings.file_sha256(f)}
    (tmp / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")   # written last: marks completion
    tmp.rename(folder)
    _catalog_stems(path, folder)
    return {n: folder / manifest["stems"][n]["file"] for n in STEM_NAMES}


# ------------------------------------------------------------------ per-song analysis
# Bump when analyze() changes what it computes, so older cached analyses are not mistaken for current ones.
ANALYZER_VERSION = "draft-analysis-2"


def _tracker_identity(tracker):
    """Name and version of the beat tracker, part of every beat/analysis cache key."""
    if tracker is beat_track:
        return _beat_this_identity()
    return getattr(tracker, "identity", f"{tracker.__module__}.{tracker.__qualname__}")


def _read_cache(path, **expect):
    """A cached JSON record, only if every expected field matches (source hash, analyzer, tracker ...)."""
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) and all(d.get(k) == v for k, v in expect.items()) else None
    except (OSError, ValueError):
        return None


def _write_atomic(path, text):
    tmp = Path(str(path) + ".partial")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def analyze(path, work, tracker=beat_track, target_period=None):
    """Everything draft needs to know about one song, cached as JSON next to the other draft files.

    Cached by the recording's SHA-256 plus the analyzer and beat-tracker identities, and checked on read: a
    different recording that happens to share a name and size (the old key) gets its own analysis."""
    path = Path(path)
    sha, tid = recordings.file_sha256(path), _tracker_identity(tracker)
    tp = None if target_period is None else round(target_period, 5)
    key = hashlib.sha256(json.dumps([ANALYZER_VERSION, tid, tp]).encode()).hexdigest()[:8]
    cache = work / f"analysis_{sha[:16]}_{key}.json"
    hit = _read_cache(cache, source_sha256=sha, analyzer=ANALYZER_VERSION, tracker=tid, target_period=tp)
    if hit:
        _catalog_analysis(path, hit, cache)
        return hit
    tcache = work / f"beats_{sha[:16]}_{hashlib.sha256(tid.encode()).hexdigest()[:8]}.json"
    got = _read_cache(tcache, source_sha256=sha, tracker=tid)
    if got:
        beats, downbeats = got["beats"], got["downbeats"]
    else:
        beats, downbeats = tracker(path)
        _write_atomic(tcache, json.dumps({"source": str(path), "source_sha256": sha, "tracker": tid, "beats": beats, "downbeats": downbeats}))
    y, _ = librosa.load(path, sr=AN_SR, mono=True)
    env_t = _env(y, AN_SR)
    g = fit_grid(y, AN_SR, 60.0 / float(np.median(np.diff(beats))), env_t=env_t)
    t0, t1 = steady_region(y, AN_SR, g["period"], g["offset"], env_t=env_t)
    if t1 - t0 < 30:
        raise ValueError(f"{path.name}: no stretch of 30 s or more holds a constant tempo (best {t1 - t0:.0f} s); draft needs a steady grid")
    a, b = np.searchsorted(env_t[1], [t0, t1])           # refit on the steady stretch alone for accuracy
    g = fit_grid(None, AN_SR, 60.0 / g["period"], span=0.01, env_t=(env_t[0][a:b], env_t[1][a:b]))
    per, off = g["period"], g["offset"]
    # A song can be felt at half or double the fitted tempo. Use the reading closest to the mix tempo, so the
    # stretch stays small.
    if target_period is not None:
        per = min((per / 2, per, per * 2), key=lambda p: abs(math.log(target_period / p)))
        off = off % per
    phase = downbeat_phase([d for d in downbeats if t0 <= d <= t1], per, off)
    dur = len(y) / AN_SR
    bar = 4 * per
    first = int(math.ceil((0 - off - per * phase) / bar))
    n_bars = int((dur - (off + per * phase + bar * first)) // bar)
    levels = []
    for k in range(first, first + n_bars):
        s = int((off + per * phase + bar * k) * AN_SR)
        levels.append(round(float(10 * np.log10(np.mean(y[s:s + int(bar * AN_SR)] ** 2) + 1e-12)), 2))
    bar_at = lambda t: (t - off - per * phase) / bar
    steady_bars = [max(int(math.ceil(bar_at(t0))), first), min(int(math.floor(bar_at(t1))), first + n_bars)]
    seg = y[int(t0 * AN_SR): int(min(t1, t0 + 240) * AN_SR)]
    tuning = float(librosa.estimate_tuning(y=seg, sr=AN_SR))
    chroma = librosa.feature.chroma_cqt(y=seg, sr=AN_SR, hop_length=512, tuning=tuning).mean(1)
    tonic, mode = estimate_key(chroma)
    out = {"file": str(path), "duration": round(dur, 2), "period": per, "offset": off, "downbeat_index": phase, "bpm": round(60 / per, 3),
           "steady_s": [round(t0, 1), round(t1, 1)], "first_bar": first, "levels_db": levels, "steady_bars": steady_bars,
           "tuning_cents": round(tuning * 100, 1), "chroma": [round(float(c), 4) for c in chroma], "key": f"{NOTE[tonic]} {mode}",
           "tonic": tonic, "mode": mode,
           "source_sha256": sha, "analyzer": ANALYZER_VERSION, "tracker": tid, "target_period": tp}
    _write_atomic(cache, json.dumps(out))
    _catalog_analysis(path, out, cache, beats={"source": str(path), "source_sha256": sha, "tracker": tid,
                                               "beats": beats, "downbeats": downbeats}, beats_cache=tcache)
    return out


def _catalog_analysis(path, an, cache, beats=None, beats_cache=None):
    """Record one draft analysis (and its beats) under the same keys `catalog.py import` uses for the cache files,
    so a later import of this job finds them already present."""
    def record(catalog, db):
        sha = catalog.register_file(db, path, "seen by automix draft")
        catalog.record_analysis(db, sha, an["analyzer"], "draft-cache", {"tracker": an["tracker"], "target_period": an["target_period"]},
                                an, source=str(cache))
        if beats:
            catalog.record_analysis(db, sha, beats["tracker"], "draft-cache", {}, beats, source=str(beats_cache))
    _to_catalog(f"analysis of {Path(path).name}", record)


def _bar_time(an, k):
    return an["offset"] + an["period"] * (an["downbeat_index"] + 4 * k)


def _block_p95_db(x, sr, block_s=0.5):
    """95th-percentile block RMS in dB: catches vocals even when they only appear in part of an excerpt."""
    mono = x if x.ndim == 1 else x.mean(1)
    hop = max(int(block_s * sr), 1)
    n = len(mono) // hop
    if n == 0:
        return -120.0
    p = (mono[:n * hop].reshape(n, hop) ** 2).mean(1)
    return float(10 * np.log10(np.percentile(p, 95) + 1e-12))


def prepare_bed_file(bed_path, stems, t0, t1, work, threshold_db=-18.0):
    """Use a vocal-free instrumental stem for the bed when its excerpt contains audible singing; leave pure
    instrumental beds untouched so they keep their native audio."""
    v_info = sf.info(stems["vocals"])
    sr = v_info.samplerate
    a, b = max(0, int(t0 * sr)), min(v_info.frames, int(t1 * sr))
    if b <= a:
        a, b = 0, v_info.frames
    voc = sf.read(stems["vocals"], start=a, stop=b, dtype="float32", always_2d=True)[0]
    inst_seg = sum(sf.read(stems[k], start=a, stop=b, dtype="float32", always_2d=True)[0] for k in ("drums", "bass", "other"))
    if _block_p95_db(voc, sr) <= _block_p95_db(inst_seg, sr) + threshold_db:
        return Path(bed_path), False
    # Named by the hashes of the stems it is summed from: a spec that used an earlier instrumental keeps pointing
    # at that exact audio, because a different bed can never be written under the same name.
    parts = hashlib.sha256("".join(recordings.file_sha256(stems[k]) for k in ("drums", "bass", "other")).encode()).hexdigest()[:16]
    out = work / f"bed_instrumental_{parts}.wav"
    if not out.exists():
        full = sum(sf.read(stems[k], dtype="float32", always_2d=True)[0] for k in ("drums", "bass", "other"))
        tmp = out.with_name(out.stem + ".partial.wav")
        sf.write(tmp, full, sr, subtype="FLOAT")
        os.replace(tmp, out)
    return out, True


def _stem_chroma(paths, t0, t1, tuning_cents=0.0):
    """Average chroma of summed harmonic stems over [t0, t1] so key shifts match the actual chords and bass."""
    info = sf.info(paths[0])
    sr = info.samplerate
    a, b = max(0, int(t0 * sr)), min(info.frames, int(t1 * sr))
    if b - a < sr:
        return None
    y = sum(sf.read(p, start=a, stop=b, dtype="float64", always_2d=True)[0].mean(1) for p in paths)
    if float(np.mean(y ** 2)) < 1e-10:
        return None
    if sr != AN_SR:
        y = librosa.resample(y, orig_sr=sr, target_sr=AN_SR)
    return librosa.feature.chroma_cqt(y=y, sr=AN_SR, hop_length=512, tuning=tuning_cents / 100.0).mean(1)


def _clamp_speech_pads(slots, lines_by_source):
    """Bound every speech cut's lead-in and tail to the gap before its neighbouring words so commentators or
    crowd shouts right after a line do not bleed into the default 0.35 s tail."""
    import automix_words
    for s in slots:
        src = s.get("source", "speech")
        lines = lines_by_source.get(src)
        if not lines or ("pad_before_s" in s and "pad_after_s" in s):
            continue
        before, after = automix_words.neighbours(lines, s["start"], s["end"])
        s.setdefault("pad_before_s", round(min(0.10, max(0.02, before - 0.03)), 2))
        s.setdefault("pad_after_s", round(min(0.35, max(0.02, after - 0.04)), 2))


# ------------------------------------------------------------------ the draft
class HarmonyClash(ValueError):
    """The vocal's lines clash with the chords under them in too many bars. The key matched; the chords did not."""


def ambience_for(sec, verses, n_bars, texture=None):
    """Background texture under the quiet sections, only when a song asks for it.

    Until 2026-12-01 every drafted song got an ocean-drum bed and chimes (copied from the Al Green "saudade"
    remix, where Pete asked for that feeling). Pete noticed every song opened with waves. A texture belongs to
    one song's mood, so the default is none."""
    if texture is None:
        return []
    if texture != "ocean":
        raise ValueError(f"unknown ambience texture {texture!r}; known: 'ocean'")
    quiet = [[0, verses[0][1]], verses[1]] + [[sec[k][0], n_bars + 3] for k in ("outro", "coda") if k in sec]
    return [{"sample": "ocean", "bars": quiet, "rms_db": -40.0},
            {"sample": "chime_slow_down", "loop": False, "at_bars": [0], "gain": 0.035},
            {"sample": "chime_down", "loop": False, "at_bars": [sec["verse 2"][0]], "gain": 0.05}]


def draft(vocal, bed, drop, out_dir, vocal_stem=None, exclude=(), tracker=beat_track, separator=separate, kit=DEFAULT_KIT, log=print,
          speech=None, exclude_speech=(), hooks=None, speech2=None, speech_pins=None, speech2_pins=None, separate_speech=(), vocal_pins=None, ambience=None,
          allow_clash=None):
    """Analyze three songs and return an automix spec (also written to <out_dir>/spec.json).
    `ambience`: None (default) adds no background texture; "ocean" adds the ocean-drum bed and chimes.
    Raises HarmonyClash when the sung lines clash with the chords under them (passage.overlap_harmony), after
    writing the draft to spec.rejected.json; `allow_clash` (the reason the rub is wanted) drafts it anyway."""
    out_dir = Path(out_dir); work = out_dir / "draft"; work.mkdir(parents=True, exist_ok=True)
    given = {"speech": speech, "speech2": speech2}          # the files as passed in, before any voice separation
    log("analyzing drop song ..."); d = analyze(drop, work, tracker)
    beat = d["period"]; bar_s = 4 * beat
    log("analyzing bed song ..."); b = analyze(bed, work, tracker, target_period=beat)
    log("analyzing vocal song ..."); v = analyze(vocal, work, tracker, target_period=beat)

    # --- drop song: drop, build and outro bars (indices are the song's own bars)
    sa, sb = d["steady_bars"]; lv = d["levels_db"]; f0 = d["first_bar"]
    da, db_ = find_drop(lv[sa - f0: sb - f0]); da += sa; db_ += sa
    if da - 8 < f0:
        raise ValueError(f"{Path(drop).name}: the loud section starts at bar {da}; draft needs 8 bars before it for the build")
    floor = np.percentile(lv, 95) - 35.0
    outro = 0
    while db_ + outro < f0 + len(lv) and lv[db_ + outro - f0] > floor and outro < 12:
        outro += 1
    ratio, locked = vocal_ratio(beat, v["period"])
    # A vocal that cannot be beat-locked gets a calm coda over the bed for its chorus instead of the drop song's outro.
    sections = section_plan(db_ - da, outro, coda_bars=0 if locked else 16)
    sec = {s["name"]: s["bars"] for s in sections}
    n_bars = sections[-1]["bars"][1]
    d1, d2 = sec["drop 1"][1] - sec["drop 1"][0], sec["drop 2"][1] - sec["drop 2"][0]

    # --- bed song: quietest audible window inside the stretch where its grid holds
    ba, bb = b["steady_bars"]; blv = b["levels_db"][ba - b["first_bar"]: bb - b["first_bar"]]
    k = pick_bed(blv, 42)
    second_from = 24
    if k is None:                                         # not enough steady bars for two different verses: reuse one
        k = pick_bed(blv, 26); second_from = 8
        if k is None:
            raise ValueError(f"{Path(bed).name}: needs 26 consecutive audible bars with a steady tempo for the verses")
    bk = k + ba
    lvl = lambda a, n: float(np.mean(b["levels_db"][a - b["first_bar"]: a - b["first_bar"] + n]))
    verse2_gain = round(float(np.clip(lvl(bk + 8, 16) - lvl(bk + second_from, 16), -6.0, 3.0)), 1)   # keep verse 2 as soft as verse 1
    bed_t0 = max(_bar_time(b, bk) - 3.0, 0.0); bed_t1 = min(_bar_time(b, bk + max(second_from + 18, 26)) + 3.0, b["duration"])

    # --- stems (drop and bed separated before key matching so harmony is measured on the actual backing stems)
    log("separating drop song stems ..."); ds = separator(Path(drop), "drop", work)
    log("separating bed song stems ..."); bs = separator(Path(bed), "bed", work)
    bed_file, bed_vocal_removed = prepare_bed_file(bed, bs, bed_t0, bed_t1, work)
    if vocal_stem is None:
        log("separating vocal ..."); vocal_stem = separator(Path(vocal), "vocal", work)["vocals"]

    # --- optional second drop: use the drop song's own second drop when one exists and holds the same grid
    da2 = da
    dd_full, dd_sr = sf.read(ds["drums"], dtype="float32", always_2d=True)
    dd_mono = dd_full.mean(1)
    bar_n = int(round(4 * d["period"] * dd_sr))
    drum_bars = []
    for bk_i in range(f0, f0 + len(lv)):
        s0 = max(0, int(round(_bar_time(d, bk_i) * dd_sr)))
        seg_d = dd_mono[s0: s0 + bar_n]
        drum_bars.append(float(10 * np.log10(np.mean(seg_d ** 2) + 1e-12)) if len(seg_d) else -120.0)
    d1_drum_ref = float(np.median(drum_bars[da - f0: db_ - f0])) if db_ > da else -120.0
    cand2 = find_second_drop(lv, db_ - f0, d2, drum_levels=drum_bars, drum_ref_db=d1_drum_ref)
    if cand2 is not None:
        import automix_scorecard as scorecard
        c_da2 = cand2[0] + f0
        t2_a, t2_b = _bar_time(d, c_da2), _bar_time(d, c_da2 + d2)
        if t2_b <= len(dd_mono) / dd_sr:
            dd_seg = dd_mono[int(t2_a * dd_sr): int(t2_b * dd_sr)]
            lock2 = scorecard.grid_lock(dd_seg, dd_sr, d["period"], 0.0, len(dd_seg) / dd_sr,
                                        offset_s=(d["offset"] - t2_a) % d["period"])
            if abs(lock2["best_shift_ms"]) <= 25.0:
                da2 = c_da2

    # --- key and tuning: vocal is the reference and is never pitched
    def shift(an, chroma_override=None):
        chroma = chroma_override if chroma_override is not None else np.array(an["chroma"])
        st = best_shift(chroma, scale_pcs(v["tonic"], v["mode"]))
        cents = v["tuning_cents"] - an["tuning_cents"]
        return round(st + (cents / 100 if abs(cents) > 8 else 0.0), 2)

    drop_chroma = _stem_chroma([ds["other"], ds["bass"]], _bar_time(d, da), _bar_time(d, db_), d["tuning_cents"])
    bed_chroma = _stem_chroma([bs["other"], bs["bass"]], bed_t0, bed_t1, b["tuning_cents"]) if bed_vocal_removed else None
    drop_st, bed_st = shift(d, drop_chroma), shift(b, bed_chroma)

    vx, vsr = sf.read(vocal_stem, always_2d=True)
    phrases = find_phrases(vx.mean(1), vsr, gap_s=0.8)    # a sung line runs through its breaths
    for p in phrases:
        p["offset_beats"] = phrase_offset_beats(p["start"], v["period"], v["offset"], v["downbeat_index"])
    if speech is not None:
        files = {"speech": speech, "speech2": speech2}
        for tag in separate_speech:                       # a speech with music under it: keep only the voice
            log(f"separating {tag} from its music ..."); files[tag] = separator(Path(files[tag]), tag, work)["vocals"]
        speech, speech2 = files["speech"], files["speech2"]
    import automix_words
    words_dir = out_dir / "words"
    originals = {"vox": (vocal_stem, vocal), "speech": (speech, given["speech"]), "speech2": (speech2, given["speech2"])}
    lines_of = {k: automix_words.load_lines(words_dir, *vals) for k, vals in originals.items()}
    if vocal_pins:                                        # a producer chose the sung lines by their words
        slots = resolve_pins(vocal_pins, bar_s, beat, lines=lines_of["vox"], ratio=ratio)
    elif locked:
        slots = plan_vocals(phrases, sections, bar_s, beat, ratio, exclude, hooks_only=speech is not None, hooks=hooks)
    else:                                                 # too far from the mix tempo: own speed, off the drops
        slots = plan_float(phrases, sections, bar_s, beat, hooks=hooks, exclude=exclude, verses=speech is None)
    speech_slots = []
    if speech is not None:                                # spoken voices: grouped into lines, placed unstretched
        def spoken(path):
            sx, ssr = librosa.load(path, sr=16000, mono=True)
            raw = find_phrases(sx, ssr)
            return group_lines(raw, max_s=3.3 * bar_s, long_s=7.2 * bar_s), raw

        sp_lines, sp_raw = spoken(speech) if not speech_pins else ([], None)
        sp2_lines, sp2_raw = spoken(speech2) if speech2 and not speech2_pins else ([], None)
        if lines_of["speech"] is None and sp_raw is None:
            sx, ssr = librosa.load(speech, sr=16000, mono=True)
            sp_raw = find_phrases(sx, ssr, gap_s=0.10, min_s=0.08)
        if speech2 and lines_of["speech2"] is None and sp2_raw is None:
            sx, ssr = librosa.load(speech2, sr=16000, mono=True)
            sp2_raw = find_phrases(sx, ssr, gap_s=0.10, min_s=0.08)
        auto = plan_speech(sp_lines, sections, bar_s, exclude_speech, second=sp2_lines or None, sung_build=not locked) \
            if not (speech_pins and (speech2_pins or not speech2)) else []
        if speech_pins and speech2 and not speech2_pins:  # first speaker pinned, second automatic
            auto = [s for s in plan_speech(sp2_lines[:1], sections, bar_s, exclude_speech, second=sp2_lines, sung_build=True)
                    if s["source"] == "speech2"]
        sp_pad_kw = dict(pad_caps=(0.10, 0.35), pad_floors=(0.02, 0.02), pad_margins=(0.03, 0.04))
        speech_slots = ([dict(s, source="speech") for s in resolve_pins(speech_pins or [], bar_s, beat, lines=lines_of["speech"], **sp_pad_kw)]
                        + auto
                        + [dict(s, source="speech2") for s in resolve_pins(speech2_pins or [], bar_s, beat, lines=lines_of["speech2"], **sp_pad_kw)])
        _clamp_speech_pads(speech_slots, {"speech": lines_of["speech"] or sp_raw, "speech2": lines_of["speech2"] or sp2_raw})
        speech_slots.sort(key=lambda s: (s["at_bar"], s["offset_beats"]))
        if not speech_slots:
            raise ValueError(f"{Path(speech).name}: no spoken lines found")
    if len(slots) < (2 if speech is not None or not locked else 4):
        raise ValueError(f"only {len(slots)} vocal phrases could be placed; the vocal stem may be empty or too continuous to split")

    # --- beds
    beds = [{"sources": ["bed"], "lane": "music", "at_bar": 0, "from_bar": bk, "bars": 25.5, "fade_in_bars": 4, "fade_out_bars": 1.5},
            {"sources": ["bed"], "lane": "music", "at_bar": sec["verse 2"][0], "from_bar": bk + second_from, "bars": 17.5,
             "gain_db": verse2_gain, "fade_out_bars": 1.5}]
    for src, lane in (("drop_other", "music"), ("drop_bass", "bass"), ("drop_drums", "drums")):
        for name, from_d in (("build 1", da), ("build 2", da2)):
            beds.append({"sources": [src], "lane": lane, "at_bar": sec[name][0], "from_bar": from_d - 8, "bars": 8,
                         "gain_db": [-11.0, -4.0], "stop_last_beats": 2.0})
        beds.append({"sources": [src], "lane": lane, "at_bar": sec["drop 1"][0], "from_bar": da, "bars": d1})
        beds.append({"sources": [src], "lane": lane, "at_bar": sec["drop 2"][0], "from_bar": da2, "bars": d2, "gain_db": 0.8})
        if "outro" in sec:
            beds.append({"sources": [src], "lane": lane, "at_bar": sec["outro"][0], "from_bar": db_, "bars": sec["outro"][1] - sec["outro"][0],
                         "gain_db": 3.0 if src == "drop_other" else 0.0})
    if "coda" in sec:                                     # the bed returns after the last drop
        beds.append({"sources": ["bed"], "lane": "music", "at_bar": sec["coda"][0], "from_bar": bk + 8,
                     "bars": sec["coda"][1] - sec["coda"][0] + 1.5, "fade_in_bars": 1, "fade_out_bars": 3})

    grid = lambda an: {"beat_s": an["period"], "offset_s": an["offset"], "downbeat_index": an["downbeat_index"]}
    has_speech = speech is not None
    drop_rms, bed_rms = (-13.5, -24.0) if has_speech else (-15.0, -22.0)
    mix_cfg = {"vocal_over_bed_db": 8.5 if has_speech else 9.0, "ride": 0.75, "ride_ref_bars": sec["verse 1"],
               "hall_db": -11.0, "delay_db": -12.5 if has_speech else -7.0, "hall_rt_s": 3.8,
               "bed_hall_send": {"bed": 0.10}}
    if has_speech:
        mix_cfg["delay_feedback"] = 0.44
    spec = {
        "name": f"{Path(vocal).stem[:24]} x {Path(bed).stem[:24]} x {Path(drop).stem[:24]}",
        "out_dir": str(out_dir), "bpm": round(60.0 / beat, 4), "beats_per_bar": 4, "bars": n_bars, "tail_s": 8.0, "target_lufs": -12.0, "seed": 5,
        "scale_pcs": scale_pcs(v["tonic"], v["mode"]),
        "sections": sections,
        "sources": {
            "vox": {"file": str(vocal_stem), "mono": True, **({"beat_s": v["period"], "offset_s": v["offset"]} if locked else {})},
            "bed": {"file": str(bed_file), **grid(b), "pitch_st": bed_st, "excerpt": [round(bed_t0, 2), round(bed_t1, 2)], "gain_db": -3.0,
                    "check_grid": b["steady_s"]},
            "drop_other": {"file": str(ds["other"]), **grid(d), "pitch_st": drop_st, "gain_db": -3.0},
            "drop_bass": {"file": str(ds["bass"]), **grid(d), "pitch_st": drop_st, "gain_db": -3.0, "mono": True},
            "drop_drums": {"file": str(ds["drums"]), **grid(d), "gain_db": -3.0, "check_grid": d["steady_s"]},   # drums are never pitched
        },
        "levels": [{"sources": ["drop_other", "drop_drums", "drop_bass"], "ref_bars": [da + min(4, (db_ - da) // 4), min(da + 20, db_)], "rms_db": drop_rms},
                   {"sources": ["bed"], "ref_bars": [bk + 8, bk + 24], "rms_db": bed_rms}],
        "beds": beds,
        "vocal": {"source": "vox", "slots": slots},
        "hall_throws": [sec["verse 2"][0]] + [sec[k][0] for k in ("outro", "coda") if k in sec],
        "mix": mix_cfg,
        "tunables": {"mix.vocal_over_bed_db": [5.0, 13.0], "mix.hall_db": [-17.0, -5.0],
                     "mix.delay_db": [-18.0, -6.0] if has_speech else [-13.0, -1.0],
                     "mix.ride": [0.35, 1.0], "mix.hall_rt_s": [2.2, 5.4]},
        "notes": {"drafted_from": {"vocal": str(vocal), "bed": str(bed), "drop": str(drop)},
                  "vocal_key": v["key"], "drop_shift_st": drop_st, "bed_shift_st": bed_st, "bed_vocal_removed": bed_vocal_removed,
                  "drop_bars": [da, db_], **({"drop2_bars": [da2, da2 + d2]} if da2 != da else {}),
                  "bed_from_bar": bk, "vocal_stretch": round(ratio, 4), "vocal_beat_locked": locked,
                  "vocal_plan": "bar-locked" if locked else "floating: tease, build, coda", "bed_stretch": round(beat / b["period"], 4)},
    }
    if speech is not None:
        spec["sources"]["speech"] = {"file": str(speech), "mono": True}
        if speech2 is not None:
            spec["sources"]["speech2"] = {"file": str(speech2), "mono": True}
        spec["speech"] = {"source": "speech", "slots": speech_slots}
        spec["notes"]["drafted_from"]["speech"] = str(speech)
    if kit is not None:
        verses = [sec["verse 1"], sec["verse 2"]]; drops = [sec["drop 1"], sec["drop 2"]]
        calm = verses + ([sec["coda"]] if "coda" in sec else [])     # heartbeat sections
        sixteenths = lambda ov: [[bt + o, vel] for bt in range(4) for o, vel in ov]
        late = [[a + 4, z] for a, z in verses]              # shaker joins 4 bars into each verse
        if drops[1][1] - drops[1][0] >= 16:                 # extra momentum on the back half of drop 2
            late.append([drops[1][0] + 8, drops[1][1]])
        drop_claps = [[a + 8, z] if z - a >= 16 else [a, z] for a, z in drops]
        spec["kit"] = str(kit)
        spec["kit_tuning"] = {"frame": round(note_in_range(v["tonic"], 60, 125), 2), "impact": round(note_in_range((v["tonic"] + 7) % 12, 40, 75), 2)}
        spec["percussion"] = [
            {"sample": "frame", "bars": [[4, calm[0][1]]] + calm[1:], "beats": [[0.0, 1.0], [1.5, 0.55]], "gain": 0.085, "hall": 0.07, "jitter_ms": 3},
            {"sample": "shaker_down", "bars": late, "beats": sixteenths([(0.0, 0.7), (0.5, 1.0)]), "gain": 0.028, "vel_random": 0.3, "jitter_ms": 3},
            {"sample": "shaker_up", "bars": late, "beats": sixteenths([(0.25, 0.45), (0.75, 0.5)]), "gain": 0.028, "vel_random": 0.3, "jitter_ms": 3},
            {"sample": "claps", "bars": drop_claps, "beats": [[1.0, 1.0], [3.0, 1.0]], "gain": 0.07, "hall": 0.08, "jitter_ms": 2},
            {"sample": "tambourine", "bars": drops, "bar_mod": [8, 7], "beats": [[3.0, 1.0]], "gain": 0.12},
        ] + [{"kind": "roll", "sample": "shaker_roll", "at_bar": a - 2, "bars": 2, "gain": 0.11} for a, _ in drops]
        spec["events"] = [e for a, _ in drops for e in (
            {"sample": "swell_long", "bar": a, "align": "peak", "gain": 0.30}, {"sample": "crash", "bar": a, "gain": 0.30},
            {"sample": "impact", "bar": a, "gain": 0.60})]
        spec["events"] += [{"sample": "crash_soft", "bar": a + 8 * i, "gain": 0.16} for a, z in drops for i in range(1, (z - a) // 8)]
        spec["events"] += [{"sample": "crash", "bar": z, "gain": 0.20} for _, z in drops if z < n_bars]
        spec["ambience"] = ambience_for(sec, verses, n_bars, texture=ambience)
    # --- harmony: the sung line against the chords actually under it, bar by bar (same key is not enough)
    import passage
    found = passage.overlap_harmony(spec)
    spec["notes"]["harmony"] = {g: {"compatible": r["compatible"], "clashing_bars": r["clashing_bars"],
                                    "judged_bars": r["judged_bars"]} for g, r in found.items()}
    clashing = {g: r for g, r in found.items() if r["compatible"] is False}
    if clashing:
        if not allow_clash:
            (out_dir / "spec.rejected.json").write_text(json.dumps(spec, indent=1))
            raise HarmonyClash("; ".join(f"vocal over {g}: {' '.join(r['reasons'])}" for g, r in clashing.items())
                               + f". The draft is kept as {out_dir / 'spec.rejected.json'}; choose other songs, or give "
                               "--allow-clash \"<why this rub is wanted>\" to draft it anyway.")
        spec["notes"]["harmony_override"] = allow_clash
    (out_dir / "spec.json").write_text(json.dumps(spec, indent=1))
    if any(lines_of.values()):                            # some voices have been transcribed: write the words down
        (out_dir / "lyric_sheet.md").write_text(automix_words.lyric_sheet(spec, lines_of), encoding="utf-8")
    return spec


def describe(spec):
    """A short readable account of what draft decided, including the phrase list to check by ear for lyrics."""
    n = spec["notes"]
    lines = [f"tempo {spec['bpm']:.2f} BPM (from the drop song); vocal song key {n['vocal_key']}"
             + ("" if n.get("vocal_beat_locked", True) else "; the vocal's tempo is too far from the mix, so it is left at its own speed"),
             f"vocal stretched x{n['vocal_stretch']}, bed x{n['bed_stretch']}; bed shifted {n['bed_shift_st']:+} st"
             + (" (vocals removed)" if n.get("bed_vocal_removed") else "") + f", drop {n['drop_shift_st']:+} st",
             f"drop = bars {n['drop_bars'][0]}-{n['drop_bars'][1]}"
             + (f" / drop 2 = bars {n['drop2_bars'][0]}-{n['drop2_bars'][1]}" if "drop2_bars" in n else "")
             + f" of the drop song; bed starts at its bar {n['bed_from_bar']}",
             "sections: " + " | ".join(f"{s['name']} {s['bars'][0]}-{s['bars'][1]}" for s in spec["sections"]),
             "vocal phrases placed (mix bar <- time in the vocal song). Draft cannot read lyrics: check these, and"
             " re-run with --skip <time> for any line you do not want:"]
    lines += [f"   bar {s['at_bar']:3d} <- {s['start']:7.2f}-{s['end']:7.2f} s" for s in spec["vocal"]["slots"]]
    if spec.get("speech"):
        lines.append("spoken lines placed (mix bar <- time in the speech file); --skip-speech <time> leaves one out:")
        lines += [f"   bar {s['at_bar']:3d} <- {s['start']:7.2f}-{s['end']:7.2f} s  ({s.get('source', 'speech')})" for s in spec["speech"]["slots"]]
    return "\n".join(lines)
