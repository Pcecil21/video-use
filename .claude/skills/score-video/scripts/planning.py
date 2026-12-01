"""Search excerpts, align musical accents and compare complete multi-recording sequences."""

from __future__ import annotations

import math
from bisect import bisect_left
from fractions import Fraction

import numpy as np

from library import encode_text, unit
from media import excluded_recordings
from sync_points import align_music_outs, bind_music_outs, deliberate_silence


def nearest(values, target):
    k = bisect_left(values, target)
    neighbors = values[max(0, k - 1) : k + 1]
    return min(neighbors, key=lambda x: abs(x - target)) if len(neighbors) else None


def sound(track, t):
    return track["profile"][min(len(track["profile"]) - 1, max(0, int(2 * t)))]


def window(track, t):
    mids = track["_mid"]
    idx = bisect_left(mids, t)
    return min(range(max(0, idx - 1), min(len(mids), idx + 1)), key=lambda i: abs(mids[i] - t))


def entry_distance(track, t):
    bars = track["downbeats"]
    beat = nearest(bars or track["beats"], t)
    return min(1, abs(t - beat) * 2) * track["grid_confidence"] if beat is not None else 0


def playback(track, seconds):
    """Address repeated passages on an unfolded source clock, then cut real source ranges."""
    normal = [(0.0, track["duration"])]
    if track["duration"] >= seconds * 0.97:
        return normal
    for loop in track["loops"]:
        a, b = loop["start"], loop["end"]
        extra = math.ceil((seconds - track["duration"]) / (b - a))
        if 0 < extra <= 6:
            return [(0.0, b)] + [(a, b)] * extra + [(b, track["duration"])]
    return normal


def slice_pieces(ranges, start, duration):
    pieces = []
    offset = 0
    for a, b in ranges:
        left, right = max(offset, start), min(offset + b - a, start + duration)
        if right > left + 1e-7:
            pieces.append({"in": round(a + left - offset, 8), "out": round(a + right - offset, 8)})
        offset += b - a
    return pieces


def candidates(track, region, first, last, rate, hits, semantic, ending):
    length = (last - first) / rate
    ranges = playback(track, length)
    available = sum(b - a for a, b in ranges)
    if available < length * 0.97 - 1e-5:
        return []
    attacks = [a["t"] for a in track["accents"] if a["strength"] >= 0.45]
    accents = attacks or (track["downbeats"] if track["grid_confidence"] > 0.45 else [])
    events = []
    elapsed = 0.0
    for a, b in ranges:
        events.extend(elapsed + t - a for t in accents if a <= t < b)
        elapsed += b - a
    targets = sorted([(h["frame"] + h["offset_frames"] - first) / rate for h in hits if h["hard"]])
    locks = region.get("source_in")
    # Retain musically meaningful entries and later beginnings of the same long recording.
    bases = set([0.0, *track["sections"], *track["downbeats"], *(w["start"] for w in track["windows"])])
    positions = {(round(t, 7), 1.0) for t in bases}
    positions.add((max(0.0, available - length), 1.0))
    if 0.97 <= available / length <= 1.03:
        positions.add((0.0, available / length))
    if targets:
        first_hit = targets[0]
        for event in events:
            positions.add((round(event - first_hit, 7), 1.0))
            if len(targets) > 1 and targets[-1] - first_hit > 0.15:
                gap = targets[-1] - first_hit
                next_event = nearest(events, event + gap)
                speed = (next_event - event) / gap if next_event is not None else 0
                if 0.97 <= speed <= 1.03:
                    positions.add((round(event - first_hit * speed, 7), speed))
    if locks is not None:
        positions = set()
        elapsed = 0.0
        for a, b in ranges:
            if a <= locks < b:
                positions.add((elapsed + locks - a, float(region.get("speed", 1.0))))
            elapsed += b - a
    best = []
    for source, speed in positions:
        if not 0.97 <= speed <= 1.03 or source < -1e-6 or source + length * speed > available + 1e-5:
            continue
        pieces = slice_pieces(ranges, max(0, source), length * speed)
        s, e = pieces[0]["in"], pieces[-1]["out"]
        left, right = sound(track, s), sound(track, e - 0.005)
        middle = pieces[len(pieces) // 2]
        wi = window(track, (middle["in"] + middle["out"]) / 2)
        char = track["windows"][wi]
        fit = (
            1.7 * float(semantic[wi])
            - 0.75
            * (abs(left["energy"] - region["energy_in"]) + abs(right["energy"] - region["energy_out"]))
            - 0.3 * entry_distance(track, s)
            - (char["voice"] * 0.75 if region["protect_speech"] else 0)
            - 4 * abs(speed - 1)
            - 0.12 * (len(pieces) - 1)
        )
        if ending:
            fit += 0.38 * math.exp(-abs(track["duration"] - e)) + 0.15 * (1 - right["energy"])
        bindings = []
        for h in hits:
            target = h["frame"] + h["offset_frames"]
            lo = bisect_left(events, source - 1e-7)
            hi = bisect_left(events, source + length * speed)
            accent = nearest(events[lo:hi], source + (target - first) / rate * speed)
            source_accent = None
            piece_index = None
            if accent is not None:
                actual = first + (accent - source) / speed * rate
                error = actual - target
                fit -= min(4, abs(error) * 0.9) if h["hard"] else min(0.18, abs(error) * 0.006)
                delta = max(0, accent - source)
                for j, p in enumerate(pieces):
                    if delta < p["out"] - p["in"] + 1e-7:
                        source_accent = p["in"] + delta
                        piece_index = j
                        break
                    delta -= p["out"] - p["in"]
            else:
                actual, error = None, None
                fit -= 4 if h["hard"] else 0
            bindings.append(
                dict(
                    h,
                    musical_frame=round(actual, 3) if actual is not None else None,
                    error_frames=round(error, 3) if error is not None else None,
                    source_accent=source_accent,
                    piece_index=piece_index,
                )
            )
        item = {
            "track": track["id"],
            "source": track["path"],
            "pieces": pieces,
            "speed": speed,
            "first": first,
            "last": last,
            "fit": round(fit, 5),
            "window_labels": char["labels"],
            "voice_likelihood": char["voice"],
            "start_energy": left["energy"],
            "end_energy": right["energy"],
            "bindings": bindings,
            "purpose": region["purpose"],
            "observation": region["observation"],
            "search": region["search"],
            "protect_speech": region["protect_speech"],
            "gain_db": round(float(np.clip(-22 - track["lufs"], -20, 5)), 2),
            "reasons": [
                f"Passage energy {left['energy']:.2f} to {right['energy']:.2f}; requested {region['energy_in']:.2f} to {region['energy_out']:.2f}.",
                f"Audio search returned {', '.join(char['labels'][:2])}.",
            ],
            "source_duration": track["duration"],
        }
        best.append(item)
    best.sort(key=lambda c: (-c["fit"], c["pieces"][0]["in"], c["speed"]))
    return best[:3]


def transition(a, b, tracks):
    if a and a["track"] and b.get("intentional_silence"):
        return 0, {
            "type": "music_out",
            "seconds": 0.18,
            "why": "Fade the outgoing music to silence by the first frame of this cue.",
        }
    if not a or not a.get("track") or not b.get("track"):
        return 0, {
            "type": "entry",
            "seconds": 0.025,
            "why": "Entry from exposed production sound or picture start.",
        }
    x, y = tracks[a["track"]], tracks[b["track"]]
    end, begin = a["pieces"][-1]["out"], b["pieces"][0]["in"]
    out, inc = sound(x, max(0, end - 0.04)), sound(y, begin)
    harmonic = float(unit(out["chroma"]) @ unit(inc["chroma"]))

    def local_tempo(track, t):
        nearby = [beat for beat in track["beats"] if abs(beat - t) < 4]
        return 60 / np.median(np.diff(nearby)) if len(nearby) > 2 else track["bpm"]

    t1, t2 = local_tempo(x, end), local_tempo(y, begin)
    tempo = min(abs(t1 * f / t2 - 1) for f in (0.5, 1, 2)) if t1 and t2 else 1
    energy = abs(out["energy"] - inc["energy"])
    phase = entry_distance(x, end) + entry_distance(y, begin)
    same_source = a["track"] == b["track"]
    if same_source and abs(end - begin) < 0.12:
        kind, sec, why = (
            "source cut",
            0.004,
            "Adjacent passages from the same recording use a short edit to avoid doubling the attacks.",
        )
    elif tempo < 0.07 and min(x["grid_confidence"], y["grid_confidence"]) > 0.5 and phase < 0.45:
        kind, sec, why = (
            "downbeat",
            0.012,
            "Pulse and bar phase support a cut; clear the outgoing attack before the incoming downbeat.",
        )
    elif (
        harmonic > 0.80
        and min(out["attack"], inc["attack"]) < 0.4
        and max(a["voice_likelihood"], b["voice_likelihood"]) < 0.73
    ):
        kind, sec, why = (
            "tail",
            0.65,
            "Compatible local pitch content supports carrying the outgoing decay over the incoming phrase.",
        )
    elif out["bass"] < 0.13 and out["attack"] > 0.40:
        kind, sec, why = (
            "percussion",
            0.12,
            "The outgoing passage has a light bass footprint and an attack that can bridge the change.",
        )
    else:
        kind, sec, why = (
            "breath",
            0.11,
            "Separate the phrases with a short dip to guide sound to avoid competing harmony or pulses.",
        )
    if kind in ("tail", "percussion"):
        headroom = (x["duration"] - end) / a["speed"]
        sec = max(0.0, min(sec, headroom))
        if sec < 0.02:
            kind, sec, why = (
                "breath",
                0.08,
                "Outgoing source tail is exhausted; release the phrase before the new entry.",
            )
    cost = (
        0.26 * energy + 0.19 * (1 - harmonic) + 0.16 * min(1, tempo) + (0.12 if kind == "breath" else 0)
    )
    if same_source:
        cost += 0.16 if abs(end - begin) > 0.02 else -0.14
    return cost, {"type": kind, "seconds": round(sec, 4), "why": why}


def check_regions(regions, clock):
    cursor = 0
    for r in regions:
        if r["first"] != cursor or not isinstance(r["last"], int) or r["last"] <= cursor:
            raise ValueError("Regions must be contiguous integer-frame intervals from frame zero")
        if not all(0 <= r[k] <= 1 for k in ("energy_in", "energy_out")):
            raise ValueError("Cue energies must be between zero and one")
        cursor = r["last"]
    if cursor != clock["frames"]:
        raise ValueError("Regions must cover the locked picture duration")


def build(clock, spot, tracks):
    if spot["picture_hash"] != clock["sha256"]:
        raise ValueError("Spotting sheet belongs to a different picture")
    excluded = excluded_recordings(spot)
    if excluded:
        tracks = [t for t in tracks if t["id"] not in excluded]
    if not tracks:
        raise ValueError("No indexed recordings available for this library")
    regions = [r.copy() for r in spot["regions"]]
    check_regions(regions, clock)
    rate = float(Fraction(clock["rate"]))
    hits = [h.copy() for h in spot["hits"]]
    align_music_outs(regions, hits, rate)
    attacks = [h for h in hits if h["musical_action"] == "attack"]
    stops = [h for h in hits if h["musical_action"] == "music_out"]
    for r in regions:
        if not r.get("allow_speech_overlap") and any(
            a * rate < r["last"] and b * rate > r["first"] for a, b in spot["speech"]
        ):
            r["protect_speech"] = True
    if sum(r["music"] for r in regions) == 1:
        idx = next(i for i, r in enumerate(regions) if r["music"])
        r = regions[idx]
        if r["last"] - r["first"] >= 4 * rate and not r.get("lock_bounds"):
            middle = (r["first"] + r["last"]) // 2
            turns = [h["frame"] for h in attacks if r["first"] + rate < h["frame"] < r["last"] - rate]
            middle = nearest(sorted(turns), middle) if turns else middle
            energy = (r["energy_in"] + r["energy_out"]) / 2
            regions[idx : idx + 1] = [
                dict(r, last=middle, energy_out=energy),
                dict(r, first=middle, energy_in=energy),
            ]
    # A long dramatic beat can require several recordings even if Gemini sees one scene.
    max_frames = max(1, int(max(t["duration"] for t in tracks) * rate))
    divided = []
    for r in regions:
        span = r["last"] - r["first"]
        count = math.ceil(span / max_frames) if r["music"] and not r.get("lock_bounds") else 1
        for j in range(count):
            p, q = j / count, (j + 1) / count
            change = r["energy_out"] - r["energy_in"]
            divided.append(
                dict(
                    r,
                    first=r["first"] + round(span * p),
                    last=r["first"] + round(span * q),
                    energy_in=r["energy_in"] + change * p,
                    energy_out=r["energy_in"] + change * q,
                )
            )
    regions = divided
    queries = encode_text([r["search"] or "quiet instrumental" for r in regions])
    lookup = {t["id"]: t for t in tracks}
    for t in tracks:
        t["_mid"] = [(w["start"] + w["end"]) / 2 for w in t["windows"]]
        t["_scores"] = queries @ np.array([w["embedding"] for w in t["windows"]], dtype=np.float32).T
    # Each state carries its actual exit frame. Adjacent placements share that frame.
    beam = [(0.0, [], 0, frozenset())]
    option_sets = []
    for i, r in enumerate(regions):
        cache = {}
        pool = sorted(tracks, key=lambda t: -max(t["_scores"][i]))[:12]
        if r.get("track_id"):
            if r["track_id"] not in lookup:
                raise ValueError(f"Locked recording is unavailable or excluded: {r['track_id']}")
            pool = [lookup[r["track_id"]]]
        ends = [r["last"]]
        if (
            i + 1 < len(regions)
            and r["music"]
            and regions[i + 1]["music"]
            and not r.get("lock_bounds")
            and not regions[i + 1].get("lock_bounds")
        ):
            flex = min(
                round(0.5 * rate),
                (r["last"] - r["first"]) // 5,
                (regions[i + 1]["last"] - r["last"]) // 5,
            )
            ends = sorted({r["last"] - flex, r["last"], r["last"] + flex})
        expanded = []
        for score, path, first, used in beam:
            for last in ends:
                if last <= first:
                    continue
                if (first, last) not in cache:
                    cue_attacks = [h for h in attacks if first <= h["frame"] + h["offset_frames"] < last]
                    options = []
                    if r["music"]:
                        for t in pool:
                            options.extend(
                                candidates(
                                    t,
                                    r,
                                    first,
                                    last,
                                    rate,
                                    cue_attacks,
                                    t["_scores"][i],
                                    i == len(regions) - 1,
                                )
                            )
                    if not options:
                        options = [
                            {
                                "track": None,
                                "first": first,
                                "last": last,
                                "fit": -4 if r["music"] else 0,
                                "purpose": r["purpose"],
                                "gap": bool(r["music"]),
                                "intentional_silence": deliberate_silence(r),
                                "bindings": cue_attacks,
                                "reason": "No usable indexed excerpt fits this duration."
                                if r["music"]
                                else (
                                    "Intentional silence."
                                    if deliberate_silence(r)
                                    else "Unobserved picture interval."
                                ),
                            }
                        ]
                    cache[first, last] = options
                options = cache[first, last]
                for cue in options:
                    cost, join = transition(path[-1] if path else None, cue, lookup)
                    rival = next(
                        (
                            o
                            for o in sorted(options, key=lambda v: -v["fit"])
                            if o["track"] != cue["track"]
                        ),
                        None,
                    )
                    chosen = dict(
                        cue,
                        transition=join,
                        alternative={
                            "track": rival["track"],
                            "source": rival.get("source"),
                            "local_fit": rival["fit"],
                        }
                        if rival
                        else None,
                    )
                    new_used = used | {cue["track"]} if cue["track"] else used
                    boundary_cost = 0.12 * abs(last - r["last"]) / rate
                    expanded.append(
                        (score + cue["fit"] - cost - boundary_cost, path + [chosen], last, new_used)
                    )
        # Keep alternatives with different last tracks and end positions for the next join.
        expanded.sort(key=lambda x: -x[0])
        beam = []
        counts = {}
        for state in expanded:
            key = (state[1][-1]["track"], state[2], min(2, len(state[3])))
            if counts.get(key, 0) < 3:
                beam.append(state)
                counts[key] = counts.get(key, 0) + 1
            if len(beam) >= 80:
                break
        option_sets.append(cache)
    if not beam:
        raise ValueError("No legal cue sequence")
    eligible = [s for s in beam if len(s[3]) >= 2]
    _, cues, _, used = max(eligible or beam, key=lambda s: s[0])
    issues = []
    if len(used) < 2:
        issues.append("The sequence contains fewer than two distinct recordings.")
    for i, c in enumerate(cues):
        c["id"] = f"cue-{i + 1:02}"
        before = cues[i - 1] if i else None
        c["bindings"] = c["bindings"] + [
            h for h in stops if c["first"] <= h["frame"] + h["offset_frames"] < c["last"]
        ]
        bind_music_outs(c, before)
        if c["track"]:
            after = cues[i + 1] if i + 1 < len(cues) else None

            def contextual(option):
                join_in = transition(before, option, lookup)[0]
                join_out = transition(option, after, lookup)[0] if after else 0.0
                return option["fit"] - join_in - join_out

            rivals = [
                o
                for o in option_sets[i][c["first"], c["last"]]
                if o["track"] and o["track"] != c["track"]
            ]
            if rivals:
                alt = max(rivals, key=contextual)
                others = {cue["track"] for j, cue in enumerate(cues) if j != i and cue["track"]}
                reason = (
                    f"Neighbor-aware fit {contextual(alt):.2f} vs selected {contextual(c):.2f}. "
                    f"Alternative entrance: {transition(before, alt, lookup)[1]['why']}"
                )
                if len(others | {alt["track"]}) < 2:
                    reason += " Substituting it would leave a single recording."
                c["alternative"] = {
                    "track": alt["track"],
                    "source": alt["source"],
                    "source_in": alt["pieces"][0]["in"],
                    "local_fit": alt["fit"],
                    "comparison": reason,
                }
        if c.get("gap"):
            issues.append(c["id"] + ": " + c["reason"] + " Needed passage: " + c["purpose"])
        for h in c["bindings"]:
            if not h["hard"]:
                continue
            if h["musical_action"] == "music_out":
                if h["error_frames"] != 0:
                    issues.append(
                        f"{c['id']}: no music-to-silence boundary at frame {h['frame'] + h['offset_frames']}."
                    )
            elif h.get("error_frames") is None or abs(h["error_frames"]) > 1:
                issues.append(f"{c['id']}: unresolved hard hit at frame {h['frame']}.")
    return {
        "format": 1,
        "picture_hash": clock["sha256"],
        **({"exclude_track_ids": sorted(excluded)} if excluded else {}),
        "clock": {
            k: clock[k] for k in ("rate", "frames", "duration", "start_frame", "start_tc", "drop_frame")
        },
        "origin": spot["origin"],
        "arc": spot["arc"],
        "speech": spot["speech"],
        "exposed_sounds": spot.get("exposed_sounds", []),
        "status": "draft" if issues else "planned",
        "issues": issues,
        "distinct_recordings": len(used),
        "cues": cues,
    }
