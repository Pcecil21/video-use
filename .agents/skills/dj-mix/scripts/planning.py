"""Turn analyzed tracks into reproducible offline DJ edits."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from statistics import median


GRID_CONFIDENCE = 0.55
KEY_CONFIDENCE = 0.25
PITCH_CLASSES = "C C# D D# E F F# G G# A A# B".split()
FLATS = {"Db": "C#", "Eb": "D#", "Gb": "F#", "Ab": "G#", "Bb": "A#"}


def number(value, name, *, default=None, minimum=0, maximum=None):
    if value is None:
        return default
    try:
        value = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number.") from exc
    if not isfinite(value) or value < minimum or (maximum is not None and value > maximum):
        raise ValueError(f"{name} is out of range.")
    return value


def name(track):
    return Path(track["path"]).name


def grid(track, field):
    return sorted({t for t in track.get(field, []) if 0 <= t < track["duration"]})


def has_grid(track):
    return (
        (track.get("bpm") or 0) > 0
        and track.get("grid_confidence", 0) >= GRID_CONFIDENCE
        and len(track.get("beats", [])) >= 8
        and len(track.get("downbeats", [])) >= 2
    )


def local_key(track, time):
    previous = [section for section in track.get("sections", []) if section["time"] <= time]
    if previous:
        section = previous[-1]
        if section.get("key") and section.get("key_confidence", track.get("key_confidence", 0)) >= KEY_CONFIDENCE:
            return section["key"]
    return track.get("key") if track.get("key_confidence", 0) >= KEY_CONFIDENCE else None


def key_parts(value):
    parts = (value or "").split()
    if len(parts) != 2 or parts[1] not in ("major", "minor"):
        return None
    pitch = FLATS.get(parts[0], parts[0])
    return (PITCH_CLASSES.index(pitch), parts[1]) if pitch in PITCH_CLASSES else None


def transpose(key, semitones):
    parts = key_parts(key)
    return f"{PITCH_CLASSES[(parts[0] + semitones) % 12]} {parts[1]}" if parts else None


def harmony(outgoing, incoming):
    left, right = key_parts(outgoing), key_parts(incoming)
    if left is None or right is None:
        return "uncertain key", 0
    interval = (right[0] - left[0]) % 12
    if left == right:
        return "same estimated key", 3
    if left[1] != right[1] and interval == (9 if left[1] == "major" else 3):
        return "relative major/minor", 2
    if left[1] == right[1] and interval in (5, 7):
        return "neighboring key by fifth", 1
    return "different tonal centers", -1


def pitch_for(outgoing, incoming, allowed):
    relation, score = harmony(outgoing, incoming)
    if score >= 1 or not allowed or not (outgoing and incoming):
        return 0, relation, score
    choices = [(harmony(outgoing, transpose(incoming, n))[1], n) for n in (-1, 1, -2, 2)]
    best_score, shift = max(choices, key=lambda pair: (pair[0], -abs(pair[1])))
    if best_score < 2:
        return 0, relation, score
    relation, score = harmony(outgoing, transpose(incoming, shift))
    return shift, relation, score


def tempo_match(track, target, tolerance, *, alias=False):
    measured = track.get("bpm") or 0
    if not target or not measured:
        return 1.0, 1.0, False
    factors = [1.0]
    if alias and has_grid(track) and track.get("meter") == 4:
        alternatives = track.get("bpm_alternatives", [])
        factors.extend(
            f for f in (0.5, 2.0) if any(abs(a / (measured * f) - 1) < 0.04 for a in alternatives)
        )
    factor = min(factors, key=lambda f: (abs(target / (measured * f) - 1), abs(f - 1)))
    speed = target / (measured * factor)
    return (speed, factor, True) if abs(speed - 1) <= tolerance else (1.0, 1.0, False)


def interpolate(value, axis, other):
    index = min(len(axis) - 1, max(1, bisect_right(axis, value)))
    lower, upper = axis[index - 1], axis[index]
    fraction = (value - lower) / (upper - lower)
    return other[index - 1] + fraction * (other[index] - other[index - 1])


@dataclass
class Window:
    index: int
    track: dict
    first: float
    speed: float
    factor: float
    matched: bool
    bpm: float | None
    source: list[float]
    target: list[float]
    bars: list[float]
    grounded: bool

    @property
    def duration(self):
        return self.target[-1]

    def at_source(self, at):
        return self.first + interpolate(at, self.target, self.source)


def build_window(index, track, target_bpm, tolerance, *, first=None, last=None, alias=False):
    speed, factor, matched = tempo_match(track, target_bpm, tolerance, alias=alias)
    measured = track.get("bpm") or 0
    bars = grid(track, "downbeats")
    if first is None:
        first = bars[0] if has_grid(track) and bars[0] <= min(12, track["duration"] / 4) else 0.0
    end = track["duration"] if last is None else last
    available = end - first
    if available <= 0:
        raise ValueError(f"Source entry is outside {name(track)}.")
    source, target = [0.0], [0.0]
    grounded = bool(has_grid(track) and bars and min(abs(first - item) for item in bars) <= 0.06)
    if matched and grounded:
        # Use observed bar anchors for drift correction. Whole-bar intervals avoid warping
        # a track's intentional swing or chasing the beat detector's per-hit jitter.
        source_bar = (60 / measured) * (track.get("meter") or 4)
        target_bar = source_bar / speed
        for source_time in bars:
            offset = source_time - first
            if offset <= 0.06 or offset >= available - 0.04:
                continue
            interval = offset - source[-1]
            count = round(interval / source_bar)
            if not 1 <= count <= 4 or abs(interval / (source_bar * count) - 1) > 0.13:
                grounded = False
                break
            # Check for excessive instantaneous stretch even when the bar counter is credible.
            if abs(interval / (target_bar * count) - 1) > 0.16:
                grounded = False
                break
            source.append(offset)
            target.append(target[-1] + count * target_bar)
        if not grounded:
            source, target = [0.0], [0.0]
    source.append(available)
    target.append(target[-1] + (available - source[-2]) / speed)
    mapped_bars = [
        interpolate(time - first, source, target) for time in bars if first + 0.06 <= time <= end
    ]
    return Window(index, track, first, speed, factor, matched, target_bpm if matched else measured or None,
                  source, target, mapped_bars, grounded)


def clip(window, first, length, at, *, stem="full", gain=None, pitch=0, lead=0.0, tail=0.0):
    source_in, source_out = window.at_source(first), window.at_source(first + length)
    data = dict(
        track=window.index,
        stem=stem,
        source_in=source_in,
        source_out=source_out,
        at=at,
        duration=length,
        gain_db=track_gain(window.track, -17) if gain is None else gain,
        pitch_semitones=pitch,
        fade_in=lead,
        fade_out=tail,
        tempo_ratio=window.speed,
        tempo_factor=window.factor,
        output_bpm=window.bpm,
    )
    # The renderer can take an affine stretch shortcut when a map is effectively linear.
    source_span = source_out - source_in
    middle = [
        [source + window.first - source_in, target - first]
        for source, target in zip(window.source, window.target)
        if first + 0.04 < target < first + length - 0.04
    ]
    if any(abs(s * length / source_span - t) > 0.012 for s, t in middle):
        data["anchors"] = [[0.0, 0.0], *middle, [source_span, length]]
    return data


def track_gain(track, goal):
    loudness = track.get("lufs")
    if loudness is None or not isfinite(loudness):
        return 0.0
    return max(-16.0, min(3.0, goal - loudness))


def energy_arc(options):
    explicit = number(options.get("peak_fraction"), "Energy peak position", maximum=1)
    if explicit is not None:
        return f"peak at {explicit:.0%} of the set", explicit
    direction = str(options.get("brief") or "").casefold()
    if any(hint in direction for hint in ("steady energy", "constant energy", "even energy")):
        return "steady", None
    if any(hint in direction for hint in ("early peak", "peak early", "peak in the first third")):
        return "early peak", 0.31
    if any(hint in direction for hint in ("peak halfway", "peak in the middle")):
        return "midpoint peak", 0.52
    if any(hint in direction for hint in ("peak late", "peaks late", "last third", "late peak", "build slowly")):
        return "late peak", 0.85
    return "build and release", 0.76


def energy_order(tracks, keep_order, peak):
    if keep_order:
        return list(range(len(tracks)))
    energies = [track.get("energy", 0.5) for track in tracks]
    low, high = min(energies), max(energies)
    peak_slot = round(peak * (len(tracks) - 1)) if peak is not None and high > low else None
    peak_track = energies.index(high) if peak_slot is not None else None
    pending = set(range(len(tracks)))
    order = []
    for i in range(len(tracks)):
        progress = i / (len(tracks) - 1)
        # Spend most of the set rising, then settle without returning to opening energy.
        if peak is None:
            level = 0.5
        elif progress == peak:
            level = 1
        elif progress < peak:
            level = progress / peak
        else:
            level = 1 - 0.28 * (progress - peak) / (1 - peak)
        desired = low + (high - low) * level

        def cost(index):
            if not order:
                return abs(energies[index] - desired), index
            left, right = tracks[order[-1]], tracks[index]
            bpm_a, bpm_b = left.get("bpm"), right.get("bpm")
            tempo = min(abs(bpm_a * f / bpm_b - 1) for f in (0.5, 1, 2)) if bpm_a and bpm_b else 0.2
            _, compatible = harmony(local_key(left, left["duration"] * 0.75), local_key(right, 2))
            score = abs(energies[index] - desired) + 0.3 * min(tempo, 0.5) - 0.035 * compatible
            return score, index

        available = pending - {peak_track} if peak_slot is not None and i < peak_slot else pending
        choice = peak_track if i == peak_slot else min(available, key=cost)
        order.append(choice)
        pending.remove(choice)
    return order


def set_bpm(tracks, requested):
    if requested is not None:
        return requested
    reliable = [track["bpm"] for track in tracks if has_grid(track)]
    observed = reliable or [track["bpm"] for track in tracks if track.get("bpm")]
    return round(median(observed), 2) if observed else None


def paired_grids(left, right):
    return bool(
        left.bpm and left.bpm == right.bpm
        and left.grounded and right.grounded and left.matched and right.matched
        and left.track.get("meter") == right.track.get("meter")
        and left.track.get("meter") in (3, 4)
    )


def transition_budget(left, right, bars, mode):
    if not paired_grids(left, right):
        return 0.0
    bar = (60 / left.bpm) * (left.track["meter"] or 4)
    if left.factor != right.factor:
        bar *= 2
    span = min(bars * bar, left.duration * 0.28, right.duration * 0.28)
    minimum_bars = 2 if mode == "club" else 1
    return int((span + 1e-8) / bar) * bar if span + 1e-8 >= minimum_bars * bar else 0.0


def chord_conflicts(left, right, left_start, right_start, duration, outgoing_pitch, incoming_pitch):
    """Count strong disjoint triads over the actual proposed overlap."""
    a, b = (window.track.get("chord_windows", []) for window in (left, right))
    if not a or not b:
        return 0, 0
    time_a, time_b = [s["start"] for s in a], [s["start"] for s in b]

    def pitches(rows, times, seconds, shift):
        index = bisect_right(times, seconds) - 1
        item = rows[index] if index >= 0 else None
        if not item or item["end"] <= seconds or item.get("confidence", 0) < 0.32:
            return None
        chord = key_parts(item.get("chord"))
        if not chord:
            return None
        root, mode = chord
        third = 4 if mode == "major" else 3
        return {(root + shift + degree) % 12 for degree in (0, third, 7)}

    step = 120 / left.bpm
    checked = conflicts = 0
    for i in range(int(duration / step)):
        time = (i + 0.5) * step
        left_notes = pitches(a, time_a, left.at_source(left_start + time), outgoing_pitch)
        right_notes = pitches(b, time_b, right.at_source(right_start + time), incoming_pitch)
        if left_notes and right_notes:
            checked += 1
            conflicts += left_notes.isdisjoint(right_notes)
    return conflicts, checked


def scheduled_advance(window, desired, lower, upper):
    nearby = [(i, t) for i, t in enumerate(window.bars, 1) if lower - 1e-7 <= t <= upper + 1e-7]
    if not nearby:
        return max(lower, min(upper, desired)), None
    phrases = [
        interpolate(section["time"] - window.first, window.source, window.target)
        for section in window.track.get("sections", [])
        if window.first < section["time"] < window.track["duration"]
    ]

    def cost(candidate):
        i, time = candidate
        section_distance = min((abs(time - edge) for edge in phrases), default=5.0)
        phrase_bonus = 0.95 if i % 8 == 0 else (0.5 if i % 4 == 0 else 0)
        return abs(time - desired) + min(section_distance, 2.0) * 0.25 - phrase_bonus

    i, time = min(nearby, key=cost)
    return time, i + 1


def plan_set(mode, tracks, options, requested, warnings):
    if requested and options.get("crossfade_cuts"):
        raise ValueError("Use --crossfade-cuts on a set with no fixed duration.")
    if len(tracks) < 2:
        raise ValueError("A set needs at least two usable recordings.")
    requested_bpm = number(options.get("bpm"), "BPM", minimum=25, maximum=350)
    bpm = set_bpm(tracks, requested_bpm)
    arc, peak = energy_arc(options)
    order = energy_order(tracks, options.get("keep_order"), peak)
    if options.get("keep_order"):
        arc = "requested track order"
        if options.get("peak_fraction") is not None:
            warnings.append("The requested track order takes priority over the energy contour.")
    tolerance = 0.065 if mode == "club" else 0.045
    by_index = {}
    active_bpm = bpm
    for i in order:
        local = tracks[i].get("bpm") or None
        if mode == "open-format" and requested_bpm is None and local:
            if not by_index or not tempo_match(tracks[i], active_bpm, tolerance, alias=True)[2]:
                active_bpm = local
        track = tracks[i]
        first = track.get("quiet_intro_seconds") if i != order[0] else None
        tail = track.get("quiet_outro_seconds", 0) if i != order[-1] else 0
        by_index[i] = build_window(i, track, active_bpm, tolerance, first=first or None,
                                   last=track["duration"] - tail, alias=mode == "open-format")
    windows = [by_index[i] for i in order]
    if requested and not options.get("keep_order") and len(windows) > 2:
        # Leave enough room for a recognizable passage when choosing from a large folder.
        preferred = max(2, int(requested / (45 if mode == "club" else 24)))
        selected = list(windows)
        peak_window = max(windows, key=lambda w: w.track.get("energy", 0.5)) if peak is not None else None
        for position in range(len(selected) - 2, 0, -1):
            if len(selected) <= preferred:
                break
            if selected[position] is peak_window:
                continue
            if sum(w.duration for w in selected) - selected[position].duration >= requested * 1.08:
                selected.pop(position)
        if len(selected) < len(windows):
            warnings.append(f"Chose {len(selected)} of {len(windows)} tracks to leave room for each passage.")
            windows = selected
    capacity = sum(w.duration for w in windows)
    if requested and requested > capacity + 1e-4:
        if not options.get("allow_repeat"):
            raise ValueError(
                f"The selected tracks provide {capacity:.0f} seconds at usable tempos. "
                f"The requested set needs {requested:.0f}. Add tracks or allow repeats."
            )
        repeated = []
        while capacity + 1e-4 < requested:
            candidate = by_index[order[len(repeated) % len(order)]]
            repeated.append(candidate)
            capacity += candidate.duration
        windows.extend(repeated)
        warnings.append(f"Reused {len(repeated)} source passages to cover the requested length.")
    bars = number(options.get("transition_bars"), "Transition bars", default=16 if mode == "club" else 2, minimum=1, maximum=64)
    if bars != int(bars):
        raise ValueError("Transition bars must be a whole number.")
    reserves = [transition_budget(a, b, bars, mode) for a, b in zip(windows, windows[1:])] + [0.0]
    duration = requested or (capacity - sum(reserves))
    if duration <= 0:
        raise ValueError("The recordings do not cover a usable set.")
    minima = [min(w.duration * 0.55, 14.0 if mode == "club" else 7.0, duration / len(windows) * 0.4) for w in windows]
    clips, joins = [], []
    remaining = duration
    position = prior_overlap = 0.0
    pitch = 0
    for i, window in enumerate(windows):
        track = window.track
        overlap = following_pitch = 0
        if i + 1 == len(windows):
            advance = min(window.duration, remaining)
        else:
            following = windows[i + 1]
            remaining_capacity = sum(w.duration for w in windows[i + 1:])
            lower = max(minima[i], prior_overlap + min(2.0, minima[i] / 2), remaining - remaining_capacity)
            upper = min(window.duration, remaining - sum(minima[i + 1:]))
            if lower > upper:
                lower = max(minima[i], remaining - remaining_capacity)
            wish = window.duration * remaining / (window.duration + remaining_capacity)
            advance, bar_number = scheduled_advance(window, wish, lower, upper)
            at_source = window.at_source(advance)
            outgoing_key = transpose(local_key(track, at_source), pitch)
            incoming_key = transpose(local_key(following.track, following.first), 0)
            shift, relation, score = pitch_for(outgoing_key, incoming_key, options.get("allow_pitch"))
            if reserves[i] and bar_number and score > 0:
                bar = 60 / window.bpm * track["meter"]
                if window.factor != following.factor:
                    bar *= 2
                limit = min(reserves[i], window.duration - advance, (remaining - advance) * 0.5)
                overlap = max(0.0, int((limit + 1e-7) / bar) * bar)
                if overlap + 1e-7 < (2 if mode == "club" else 1) * bar:
                    overlap = 0.0
            chord_clash = False
            if overlap:
                conflicts, compared = chord_conflicts(window, following, advance, 0, overlap, pitch, shift)
                if compared >= 3 and conflicts / compared > 0.5:
                    overlap = 0.0
                    chord_clash = True
            if overlap:
                following_pitch = shift
                reason = (
                    f"Aligned bar starts at {window.bpm:g} BPM. {relation.capitalize()}. "
                    "Handed off the bass during the overlap."
                )
                if shift:
                    reason += f" Incoming pitch shifts {shift:+d} semitones."
                if window.factor != following.factor:
                    reason += " The blend uses a half/double-time relationship."
                kind = "beatmatched blend"
            else:
                why = []
                if not paired_grids(window, following):
                    why.append("tempo, meter, or beat grid did not support a reliable shared blend")
                if score <= 0:
                    why.append(relation)
                if chord_clash:
                    why.append("the estimated chords repeatedly clashed in the overlap")
                if not why:
                    why.append("available source room did not support a full-bar overlap")
                reason = f"Used a short handoff with separate fades because {' and '.join(why)}."
                kind = "downbeat cut" if bar_number else "short cut"
                if options.get("crossfade_cuts"):
                    # Move the following song earlier while retaining both source spans.
                    overlap = min(60 / (window.bpm or 120), (advance - prior_overlap) / 2,
                                  following.duration / 4, minima[i + 1] / 2)
                    if overlap > 0:
                        advance -= overlap
                        duration -= overlap
                        remaining -= overlap
                        at_source = window.at_source(advance)
                        outgoing_key = transpose(local_key(track, at_source), pitch)
                        bar_number = None
                        kind = "short crossfade"
                        reason = f"Overlapped the full mixes for {overlap:.2f}s because {' and '.join(why)}."
                    else:
                        overlap = 0.0
            joins.append(dict(
                at=position + advance,
                type=kind,
                reason=reason,
                from_track=window.index,
                to_track=following.index,
                from_bar=bar_number,
                to_bar=1 if following.grounded else None,
                source_out=at_source,
                source_in=following.first,
                overlap_seconds=overlap,
                from_key=outgoing_key,
                to_key=transpose(incoming_key, following_pitch),
                key_compatibility=harmony(outgoing_key, transpose(incoming_key, following_pitch))[0],
                tempo_match=f"{window.bpm:g} BPM, bar aligned" if kind == "beatmatched blend" else "Independent cue clocks",
            ))
        length = min(window.duration, advance + overlap)
        if length <= 0:
            raise ValueError("The requested length leaves no playable room for a selected cue.")
        fade_in = prior_overlap or min(0.07 if i else 0.38, length * 0.2)
        fade_out = overlap or min(1.2 if i + 1 == len(windows) else 0.07, length * 0.2)
        placed = clip(window, 0, length, position, pitch=pitch, lead=fade_in, tail=fade_out)
        if prior_overlap:
            placed["bass_in"] = prior_overlap
        if overlap:
            placed["bass_out"] = overlap
        clips.append(placed)
        if (mode == "club" or requested_bpm) and bpm and not window.matched:
            warnings.append(f"{name(track)} plays at its source tempo because it falls outside the blend range.")
        elif window.matched and not window.grounded:
            warnings.append(f"{name(track)} has an uncertain bar grid. Used constant tempo correction and a short handoff.")
        position += advance
        remaining -= advance
        prior_overlap, pitch = overlap, following_pitch
    if abs(position - duration) > 0.003:
        warnings.append(f"The set reached {position:.2f} of the requested {duration:.2f} seconds.")
    tempos = {w.bpm for w in windows if w.bpm}
    strongest = max(clips, key=lambda c: tracks[c["track"]].get("energy", 0.5))
    return dict(
        clips=clips, transitions=joins,
        bpm=next(iter(tempos)) if len(tempos) == 1 else bpm if mode == "club" else None,
        duration=position, energy_arc=arc,
        peak_fraction=peak, peak_track=strongest["track"],
        estimated_peak_at=strongest["at"] + strongest["duration"] / 2,
    )


def stem_track(track, role):
    supplied = track.get("stems", {})
    if not supplied.get(role):
        raise ValueError(f"{name(track)} has no usable {role} stem. Supply a stem or run separation.")
    quality = track.get("stem_quality", {}).get(role)
    status = quality.get("status") if isinstance(quality, dict) else quality
    if status is False or status in ("failed", "poor", "unusable", "blocked"):
        raise ValueError(f"The {role} stem for {name(track)} failed review. Use a clean replacement stem.")
    stats = track.get("stem_analysis", {}).get(role) or {}
    effective = dict(track)
    # A separated vocal often has no detectable meter. The aligned full mix supplies
    # its beat grid unless the caller explicitly gives a reliable replacement grid.
    if has_grid(stats):
        effective.update(stats)
    else:
        for field in ("duration", "lufs"):
            if stats.get(field) is not None:
                effective[field] = stats[field]
    effective["path"] = track["path"]
    return effective


def plan_mashup(tracks, options, requested, warnings):
    if len(tracks) != 2:
        raise ValueError("Supply two recordings for a mashup. The first supplies vocals and the second accompaniment.")
    vocal, backing = stem_track(tracks[0], "vocals"), stem_track(tracks[1], "instrumental")
    bpm = number(options.get("bpm"), "BPM", default=backing.get("bpm") or None, minimum=25, maximum=350)
    if not bpm:
        raise ValueError("No backing tempo was measured. Supply a BPM and a reliable beat grid.")
    v_in = number(options.get("vocal_in"), "Vocal source entry")
    b_in = number(options.get("backing_in"), "Backing source entry")
    v = build_window(0, vocal, bpm, 0.09, first=v_in, alias=True)
    b = build_window(1, backing, bpm, 0.09, first=b_in, alias=True)
    if not (v.matched and b.matched):
        raise ValueError("The vocal and backing need more than nine percent tempo correction. Choose closer tempos or supply revised stems.")
    if not (v.grounded and b.grounded):
        warnings.append("One or both stem entries lack a verified downbeat. Confirm vocal pickups in the audition and adjust cue points as needed.")
    meters = (vocal.get("meter"), backing.get("meter"))
    if all(meters) and meters[0] != meters[1]:
        raise ValueError("The source meters differ. Choose a backing with a matching meter or supply manually realigned stems.")
    offset = number(options.get("vocal_offset"), "Vocal placement offset", default=0.0, minimum=-3600)
    vocal_at, backing_at = max(0.0, offset), max(0.0, -offset)
    available = min(v.duration + vocal_at, b.duration + backing_at)
    duration = requested or available
    if duration > available + 1e-5:
        raise ValueError(f"The two aligned stems cover only {available:.2f} seconds. Shorten the mashup or choose earlier source cue points.")
    if duration - max(vocal_at, backing_at) < min(4.0, 240 / bpm):
        raise ValueError("The stem placements leave too little overlap for a mashup.")
    vocal_key, backing_key = local_key(vocal, v.first), local_key(backing, b.first)
    pitch, relation, score = pitch_for(backing_key, vocal_key, options.get("allow_pitch"))
    if score < 0:
        raise ValueError(f"The estimated vocal key {vocal_key} and accompaniment key {backing_key} clash. Enable a small pitch adjustment or choose a different backing.")
    warnings.append("Audition the chords under each vocal phrase. A compatible key estimate does not establish chord-level fit, and separation can leave bleed.")
    if score == 0:
        warnings.append("The local stem keys are uncertain. Review the audition before using the full mashup.")
    backing_length, vocal_length = duration - backing_at, duration - vocal_at
    clips = [
        clip(b, 0, backing_length, backing_at, stem="instrumental",
             gain=track_gain(backing, -18) - 4,
             lead=min(0.18, backing_length * 0.15), tail=min(0.7, backing_length * 0.25)),
        clip(v, 0, vocal_length, vocal_at, stem="vocals",
             gain=track_gain(vocal, -18) - 2, pitch=pitch,
             lead=min(0.04, vocal_length * 0.15), tail=min(0.25, vocal_length * 0.25)),
    ]
    reason = f"Placed the vocal over the accompaniment at {bpm:g} BPM with {relation}."
    if pitch:
        reason += f" Vocal shifted {pitch:+d} semitones."
    if offset:
        reason += f" Applied the requested {offset:+.2f} second vocal offset."
    overlap_at = max(vocal_at, backing_at)
    conflicts, compared = chord_conflicts(b, v, overlap_at - backing_at, overlap_at - vocal_at,
                                           duration - overlap_at, 0, pitch)
    if compared >= 3 and conflicts / compared >= 0.35:
        warnings.append(f"Estimated chords clash in {conflicts} of {compared} comparable windows. Review the overlap before use.")
    return dict(
        clips=clips,
        transitions=[dict(
            at=max(vocal_at, backing_at), type="vocal entrance", reason=reason,
            from_track=1, to_track=0, source_out=None, source_in=v.first,
            from_key=backing_key, to_key=transpose(vocal_key, pitch),
            key_compatibility=relation, tempo_match=f"{bpm:g} BPM",
            overlap_seconds=duration - overlap_at,
            chord_estimates=dict(clashing=conflicts, compared=compared),
        )],
        bpm=bpm,
        duration=duration,
        audition=dict(at=overlap_at, duration=min(22.0, duration - overlap_at)),
    )


def plan_remix(tracks, options, requested, warnings):
    if len(tracks) != 1:
        raise ValueError("A remix takes one recording. Use mashup or a set for multiple tracks.")
    track = tracks[0]
    target_bpm = number(options.get("bpm"), "BPM", default=track.get("bpm") or None, minimum=25, maximum=350)
    window = build_window(0, track, target_bpm, 0.09)
    if target_bpm and not window.matched and options.get("bpm") is not None:
        raise ValueError("The requested remix tempo is outside the safe adjustment range for this recording.")
    add_beat = bool(options.get("add_beat"))
    if add_beat and not (target_bpm and window.grounded):
        raise ValueError("An original drum bed needs a confident source grid. Supply or correct the downbeats and BPM.")
    meter = track.get("meter") or 4
    if add_beat and meter != 4:
        raise ValueError("The new drum bed uses 4/4. Use a 4/4 source or render the remix without the drum bed.")
    bar = 60 / target_bpm * meter if target_bpm else 0
    structure = []
    if window.grounded and len(window.bars) >= 8 and bar:
        length = requested or min(window.duration * 0.86, window.duration)
        budget = max(1, round(length / bar))
        if budget >= 8:
            intro = max(2, budget // 5)
            hook = max(2, budget * 2 // 5)
            break_bars = max(1, budget // 5)
            reprise = budget - intro - hook - break_bars
            if reprise > 0:
                sections = [
                    (interpolate(s["time"] - window.first, window.source, window.target), s)
                    for s in track.get("sections", [])
                    if window.first <= s["time"] < track["duration"]
                ]

                def part(phrase_bars, desired_fraction, high, avoid=()):
                    span = phrase_bars * bar
                    pool = [t for t in [0.0, *window.bars] if t + span <= window.duration + 1e-8]
                    alternatives = [t for t in pool if all(abs(t - fixed) >= bar for fixed in avoid)]
                    if alternatives:
                        pool = alternatives
                    if not pool:
                        raise ValueError("One remix section cannot fit in the recording. Request fewer bars.")

                    def loss(t):
                        near = min(sections, key=lambda p: abs(t - p[0]), default=(t, {}))
                        entry, assessment = near
                        energy = assessment.get("energy", track.get("energy", 0.5))
                        label = assessment.get("label", "").lower()
                        reward = (1.0 if high else -1.0) * energy
                        if high and ("hook" in label or "chorus" in label):
                            reward += 0.18
                        return abs(t / window.duration - desired_fraction) - reward + min(0.2, abs(t - entry) / 10)

                    return min(pool, key=loss), span

                hook_start, _ = part(max(hook, reprise), 0.48, True, avoid=(0.0,))
                break_start, break_span = part(break_bars, 0.31, False, avoid=(0.0, hook_start))
                if intro * bar <= window.duration:
                    structure = [
                        ("intro", 0.0, intro * bar),
                        ("featured phrase", hook_start, hook * bar),
                        ("breakdown", break_start, break_span),
                        ("reprise", hook_start, reprise * bar),
                    ]
    if not structure:
        length = requested or window.duration
        if length > window.duration + 1e-5:
            raise ValueError("The source has too little material for the requested length with its current beat grid.")
        if not add_beat:
            raise ValueError("The source has too few reliable musical bars for a rearrangement. Supply a corrected grid or request a new beat layer.")
        structure = [("source with new drum bed", 0, length)]
    duration = sum(length for _, _, length in structure)
    if requested and abs(requested - duration) > 0.02:
        warnings.append(f"Rounded to {duration:.2f} seconds to preserve full musical bars.")
    stems = ["full"]
    if add_beat and {"vocals", "bass", "other"} <= {k for k, value in track.get("stems", {}).items() if value}:
        try:
            for stem in ("vocals", "bass", "other"):
                stem_track(track, stem)
        except ValueError as exc:
            warnings.append(f"{exc} Kept the full mix and allowed extra room for the new drum bed.")
        else:
            stems = ["vocals", "bass", "other"]
    elif add_beat:
        warnings.append("A clean drum-separated source was unavailable. Kept the full mix and allowed extra room for the new drum bed.")
    clips, joins, arrangement = [], [], []
    at = 0.0
    for i, (section, source_at, length) in enumerate(structure):
        arrangement.append(dict(name=section, at=at, duration=length, source_in=window.at_source(source_at)))
        for stem in stems:
            clips.append(clip(
                window, source_at, length, at, stem=stem,
                gain=track_gain(track, -17) - (4 if add_beat else 0),
                lead=min(length / 8, 0.09 if i else 0.23),
                tail=min(length / 8, 0.12 if i + 1 < len(structure) else 1.1),
            ))
        if i:
            joins.append(dict(
                at=at, type="phrase edit", reason=f"Cut into the {section} at an estimated bar start.",
                from_track=0, to_track=0, source_in=window.at_source(source_at),
                key_compatibility="Same recording. Check local chord continuity.",
                tempo_match=f"{target_bpm:g} BPM",
            ))
        at += length
    return dict(
        clips=clips, transitions=joins, bpm=target_bpm, duration=duration,
        add_beat=add_beat, arrangement=arrangement,
    )


def plan_mix(mode, tracks, options):
    """Build a plan without reading, changing, or rendering any audio file."""
    if not tracks or any(
        not isinstance(t.get("duration"), (int, float)) or not isfinite(t["duration"]) or t["duration"] <= 0
        for t in tracks
    ):
        raise ValueError("Planning needs analyzed recordings with positive durations.")
    warnings = [f"{name(track)}: {warning}" for track in tracks for warning in track.get("warnings", [])]
    requested = number(options.get("duration"), "Set length in seconds", minimum=1.0)
    if mode in ("club", "open-format"):
        plan = plan_set(mode, tracks, options, requested, warnings)
    elif mode in ("remix", "mashup"):
        planner = plan_remix if mode == "remix" else plan_mashup
        plan = planner(tracks, options, requested, warnings)
    else:
        raise ValueError(f"Unsupported mix mode: {mode}")
    return dict(
        mode=mode, requested_duration=requested, style=options.get("style"),
        warnings=list(dict.fromkeys(warnings)), **plan,
    )
