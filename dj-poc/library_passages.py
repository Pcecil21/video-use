"""Measure existing separated audio on its source clock and identify audition candidates."""

import re
from difflib import SequenceMatcher

import numpy as np
import soundfile as sf
from scipy.signal import butter, find_peaks, sosfilt

import passage

ROLES = ("drums", "bass", "other", "vocals")
HOP_S = 0.025


def power_db(power):
    return 10 * np.log10(np.maximum(power, 1e-12))


def stem_frames(path, role):
    """25 ms stereo mean-square frames. Keep short vocal peaks and drum attacks between bar lines."""
    parts, lows, highs = [], [], []
    with sf.SoundFile(path) as f:
        sr, n = f.samplerate, len(f)
        hop = round(sr * HOP_S)
        if role != "vocals":
            sos = butter(2, 150, "lowpass", fs=sr, output="sos")
            state = np.zeros((len(sos), 2, f.channels))
        for block in f.blocks(blocksize=hop * 400, dtype="float32", always_2d=True):
            size = len(block) // hop * hop
            if not size:
                continue
            audio = block[:size].reshape(-1, hop, f.channels)
            parts.append(np.mean(audio**2, axis=(1, 2)))
            if role != "vocals":
                low, state = sosfilt(sos, block[:size], axis=0, zi=state)
                lows.append(np.mean(low.reshape(audio.shape) ** 2, axis=(1, 2)))
            if role == "drums":
                highs.append(np.mean(np.diff(audio, axis=1) ** 2, axis=(1, 2)))
    return (
        (sr, n),
        np.concatenate(parts),
        (np.concatenate(lows) if lows else None, np.concatenate(highs) if highs else None),
    )


def bridge_downbeats(beats, downbeats):
    """Interpolate only gaps bracketed by two steady runs in the same meter, tempo and phase."""
    down = np.asarray(downbeats)
    counts = np.diff(np.searchsorted(beats, down - 0.045))
    periods = np.diff(down)
    runs = []
    for i in range(len(periods) - 2):
        triple = periods[i : i + 3]
        per = float(np.median(triple))
        meter = int(counts[i])
        if (
            meter < 2
            or meter > 8
            or not np.all(counts[i : i + 3] == meter)
            or np.max(np.abs(triple / per - 1)) > 0.035
        ):
            continue
        if runs and i <= runs[-1][1] and meter == runs[-1][2] and abs(per / runs[-1][3] - 1) < 0.035:
            runs[-1][1] = i + 3
        else:
            runs.append([i, i + 3, meter, per])
    replacements = {}
    regions = []
    for left, right in zip(runs, runs[1:]):
        i, j = left[1], right[0]
        if j <= i or left[2] != right[2] or abs(left[3] / right[3] - 1) > 0.018:
            continue
        per = (left[3] + right[3]) / 2
        gap = down[j] - down[i]
        n = round(gap / per)
        if not 1 <= n <= 16 or abs(gap - n * per) > min(0.13, 0.075 * per):
            continue
        expected = np.linspace(down[i], down[j], n + 1)
        if len(expected) == j - i + 1 and np.max(np.abs(expected - down[i : j + 1])) < 0.05:
            continue
        replacements[i] = (j, expected[:-1])
        regions.append((float(down[i]), float(down[j]), left[2]))
    corrected = []
    i = 0
    while i < len(down):
        if i in replacements:
            i, dates = replacements[i]
            corrected.extend(dates)
        else:
            corrected.append(down[i])
            i += 1
    return np.asarray(corrected), regions


def measure_bars(paths, grid, source_duration):
    energy, low_bands = {}, {}
    shape = None
    for role in ROLES:
        spec, energy[role], (low, high) = stem_frames(paths[role], role)
        if shape is not None and spec != shape:
            raise ValueError("The four stems have different lengths or sample rates")
        shape = spec
        if low is not None:
            low_bands[role] = low
        if role == "drums":
            tops = high
    sr, frames = shape
    duration = frames / sr
    if abs(source_duration - duration) > 0.18:
        raise ValueError(f"Source/stem durations disagree: {source_duration:.3f} vs {duration:.3f} seconds")
    beats = np.asarray(grid["beats"])
    down = np.asarray(grid["downbeats"])
    # Only complete, observed bar intervals; do not count the file's pickup as bar 1.
    down = down[(down >= 0) & (down <= duration)]
    down, inferred = bridge_downbeats(beats, down)
    kick = low_bands["drums"]
    low_total = sum(low_bands.values())
    step = round(sr * HOP_S) / sr
    frame_times = (np.arange(len(kick)) + 0.5) * step
    cuts = np.searchsorted(frame_times, down)
    inst = energy["drums"] + energy["other"] + energy["bass"]
    # Relative level is evaluated in the same short window as the vocal, including exposed syllables.
    vdb = power_db(energy["vocals"])
    vr = vdb - power_db(inst)
    # Percussion attacks, including snare rolls and hats that a kick-only measure misses.
    top_db = np.maximum(power_db(tops), -73)
    attacks = find_peaks(np.diff(top_db, prepend=top_db[0]), height=3.5, distance=2)[0]
    attack_times = frame_times[attacks[top_db[attacks] > -52]]
    low_db = power_db(low_total)
    bars = []
    for i, (x, y) in enumerate(zip(cuts, cuts[1:])):
        if y <= x:
            raise ValueError("Two downbeats fall in the same audio frame")
        a, b = float(down[i]), float(down[i + 1])

        def avg_db(values):
            return round(float(power_db(np.mean(values[x:y]))), 2)

        # Count beats within the detected bar, allowing model rounding at its boundaries.
        count = np.searchsorted(beats, b - 0.045) - np.searchsorted(beats, a - 0.045)
        local = vdb[x:y]
        foreground = (local > -43) & (vr[x:y] > -20)
        inferred_meter = next((m for begin, end, m in inferred if begin <= a < end), None)
        pre, before, at, after = np.searchsorted(frame_times, [a - 0.16, a - 0.045, a - 0.025, a + 0.095])
        # A rise halfway through the first bar is not a drop on this downbeat.
        onset_rise = (
            float(np.max(low_db[at:after]) - np.median(low_db[pre:before]))
            if before > pre and after > at
            else 0.0
        )
        bars.append(
            dict(
                bar=i + 1,
                start=round(a, 4),
                end=round(b, 4),
                beats=int(count),
                inferred_meter=inferred_meter,
                onset_rise_db=round(onset_rise, 2),
                **{r: avg_db(energy[r]) for r in ROLES},
                kick=avg_db(kick),
                tops=avg_db(tops),
                low=avg_db(low_total),
                music=avg_db(inst),
                vocal_p95=round(float(np.percentile(local, 95)), 2),
                vocal_peak=round(float(np.max(local)), 2),
                foreground_frames=int(np.count_nonzero(foreground)),
                attacks=int(np.searchsorted(attack_times, b) - np.searchsorted(attack_times, a)),
            )
        )
    return bars


def quiet_vocal(bar):
    return (
        bar["vocal_p95"] <= -40
        and bar["vocal_peak"] <= -33
        and bar["vocals"] <= bar["music"] - 23
        and bar["foreground_frames"] == 0
    )


def build_drops(bars, grid):
    """Eight tracked bars of developing energy, then a sustained rhythm entrance with two clear bars."""
    if len(bars) < 10:
        return []
    results = []
    for i in range(8, len(bars) - 1):
        lead, landing = bars[i - 8 : i], bars[i : i + 2]
        if not all(quiet_vocal(b) for b in landing):
            continue

        def med(span, key):
            return float(np.median([b[key] for b in span]))

        # The drop must last beyond a single impact or drum fill.
        if landing[0]["onset_rise_db"] < 4.5 or any(
            b["drums"] < -30 or b["low"] < -33 or b["music"] < -27 for b in landing
        ):
            continue
        soft = med(lead[-2:], "low")
        low_jump = min(b["low"] for b in landing) - soft
        # Compare against the full lead-in too; a one-beat hole in a steady groove is not a new drop.
        low_contrast = med(landing, "low") - med(lead, "low")
        if (
            low_jump < 4
            or low_contrast < 2.5
            or landing[0]["low"] - lead[-1]["low"] < 3
            or sum(b["music"] > -43 for b in lead) < 6
        ):
            continue
        # A build can gain level, add drum subdivisions, or thin its low end under a sustained upper part.
        first, last = lead[:3], lead[-3:]
        rise = med(last, "music") - med(first, "music")
        hat_rise = med(last, "tops") - med(first, "tops")
        roll = med(last, "attacks") - med(first, "attacks")
        withdrawal = med(first, "low") - med(last, "low")
        if rise >= 1.8:
            shape = "instrumental level rises"
        elif hat_rise >= 3 and med(last, "tops") > -48:
            shape = "upper percussion builds"
        elif roll >= 2 and med(last, "attacks") >= 3:
            shape = "drum attacks get denser"
        elif withdrawal >= 3 and med(last, "other") > -34:
            shape = "bass pulls back under a sustained instrumental"
        else:
            continue
        window = lead + landing
        dt = np.asarray([b["end"] - b["start"] for b in window])
        counts = [b["inferred_meter"] or b["beats"] for b in window]
        meter = max(sorted(set(counts)), key=counts.count)
        if meter < 2 or meter > 8 or counts.count(meter) < 8 or max(abs(dt / np.median(dt) - 1)) > 0.30:
            continue  # not enough evidence to call this an eight-bar build
        start, drop, end = lead[0]["start"], landing[0]["start"], landing[-1]["end"]
        timing = passage.timing(grid["beats"], grid["downbeats"], start - 0.001, end + 0.001)
        flags = list(timing["reasons"]) + list(timing["warnings"])
        if any(b["inferred_meter"] for b in window):
            flags.insert(0, "downbeats interpolated between two measured runs; check phase by ear")
        if counts.count(meter) != len(counts):
            flags.append("beat count changes within these ten bars")
        if meter != 4:
            flags.append(f"tracker counts {meter} beats per bar; check the meter")
        if grid["confidence"] is not None and grid["confidence"] < 0.65:
            flags.append("low whole-file grid confidence")
        if grid.get("legacy"):
            flags.append("legacy grid linked by name and size")
        # A stable landing does not establish an absolute bar number through an unmetered intro.
        ordinal_uncertain = any(b["inferred_meter"] or b["beats"] != meter for b in bars[: i - 8])
        score = (
            min(low_jump, 18)
            + 0.5 * min(low_contrast, 12)
            + 0.5 * min(max(rise, 0), 8)
            + 0.3 * min(max(roll, 0), 6)
            - 3 * bool(flags)
        )
        results.append(
            dict(
                start=start,
                drop=drop,
                end=end,
                first_bar=lead[0]["bar"],
                last_bar=lead[-1]["bar"],
                drop_bar=landing[0]["bar"],
                clear_through_bar=landing[-1]["bar"],
                bpm=timing["bpm"],
                meter=meter,
                uncertain=bool(flags),
                ordinal_uncertain=ordinal_uncertain,
                downbeat_note="; ".join(flags) if flags else "locally consistent machine grid",
                build=shape,
                low_jump_db=round(low_jump, 1),
                onset_rise_db=landing[0]["onset_rise_db"],
                vocal_p95_db=max(b["vocal_p95"] for b in landing),
                score=round(score, 2),
            )
        )
    # Several nearby bar lines can describe the same entrance. Retain its strongest measured landing.
    picks = []
    for hit in sorted(results, key=lambda h: -h["score"]):
        if all(abs(other["drop_bar"] - hit["drop_bar"]) >= 8 for other in picks):
            picks.append(hit)
    return sorted(picks, key=lambda h: h["start"])


_WORDS = re.compile(r"[a-z0-9]+(?:'[a-z0-9]+)*")
_STOP = re.compile(r"[.!?][\"'”’)]*$")
_PROFANE = re.compile(
    r"\b(?:\w*fuck\w*|\w*shit\w*|bitch\w*|cunt\w*|ass(?:es|hole\w*)?|bastards?|"
    r"dick(?:s|head\w*)?|piss\w*|damn\w*|goddam\w*|crap\w*|hell|sluts?|whores?|"
    r"fagg?ots?|nigg\w*|motherf\w*|bullsh\w*)\b|\*{2,}|[a-z][*#@]+[a-z]|\[(?:bleep|censored)\]",
    re.I,
)
_HANGING = set(
    "a an the to of with by from but and or because if when that than your our my their very".split()
)


def tokens(text):
    return _WORDS.findall(text.lower().replace("’", "'"))


def speech_levels(path):
    """10 ms voice-band energy frames on the clip clock, for checking the sound at a proposed cut."""
    audio, rate = sf.read(path, dtype="float32", always_2d=True)
    hop = round(rate * 0.01)
    voice = sosfilt(
        butter(2, [150, min(5500, rate * 0.45)], btype="bandpass", fs=rate, output="sos"), audio, axis=0
    )
    n = len(voice) // hop
    levels = power_db(np.mean(voice[: n * hop].reshape(n, hop, -1) ** 2, axis=(1, 2)))
    return levels, hop / rate, len(audio) / rate


def quiet_end(levels, step, start, last_word_end, next_word_start):
    """Find 60 ms of decay beyond the word. A transcript pause alone can contain ongoing sound."""
    a = max(0, int(start / step))
    b = min(len(levels), int(np.ceil(last_word_end / step)))
    if b <= a:
        return None
    active = float(np.percentile(levels[a:b], 75))
    # Leave room on both sides when two sentences follow one another closely.
    search_end = last_word_end + min(0.42, (next_word_start - last_word_end) * 0.8)
    for j in range(int(np.ceil((last_word_end + 0.12) / step)), min(len(levels), int(search_end / step)) + 1):
        tail = float(np.percentile(levels[max(0, j - 6) : j], 85))
        if tail <= -46 or active - tail >= 9:
            return round(j * step, 3), round(active - tail, 1)
    return None


def speech_tail(spans, start, stop, next_word):
    """Require detected voice at the end of the utterance followed by a measurable break in voice."""
    for i, (begin, end) in enumerate(spans):
        if end < max(start, stop - 0.28) or end > stop + 0.24 or begin >= stop:
            continue
        next_voice = spans[i + 1][0] if i + 1 < len(spans) else next_word
        safe = min(next_word - 0.04, next_voice - 0.03, stop + 0.42)
        wanted = max(stop + 0.12, end + 0.11)
        if wanted <= safe:
            return round(wanted, 3)
    return None


def clean_lines(transcript, quote, duration, levels, step, activity=()):
    """Require an independently matched complete reference sentence and room for its final word to decay."""
    words = [w for w in transcript["words"] if w.get("type", "word") == "word" and tokens(w["text"])]
    spoken, owners = [], []
    for n, w in enumerate(words):
        ts = tokens(w["text"])
        spoken.extend(ts)
        owners.extend([n] * len(ts))
    lines = []
    # The curated clip quote supplies sentence context. The recognizer supplies clip-relative word times.
    for clause in re.split(r"(?<=[.!?])\s+", quote.replace("…", "...").strip()):
        wanted = tokens(clause)
        if (
            not _STOP.search(clause)
            or "..." in clause
            or len(wanted) < 3
            or wanted[-1] in _HANGING
            or _PROFANE.search(clause)
        ):
            continue
        options = []
        for i, token in enumerate(spoken):
            if token != wanted[0]:
                continue
            for n in range(max(3, len(wanted) - 2), len(wanted) + 3):
                chunk = spoken[i : i + n]
                if len(chunk) != n or chunk[-1] != wanted[-1]:
                    continue
                similarity = SequenceMatcher(None, wanted, chunk, autojunk=False).ratio()
                if similarity >= 0.88:
                    options.append((similarity, owners[i], owners[i + n - 1]))
        # A sentence can be repeated inside one clip. Keep distinct occurrences.
        claimed = set()
        for similarity, first, last in sorted(options, key=lambda x: -x[0]):
            if claimed.intersection(range(first, last + 1)):
                continue
            span = words[first : last + 1]
            text = " ".join(w["text"] for w in span)
            if _PROFANE.search(text):
                continue
            a, b = span[0]["start"], span[-1]["end"]
            prev = words[first - 1]["end"] if first else 0.0
            nxt = words[last + 1]["start"] if last + 1 < len(words) else duration
            before, after = a - prev, nxt - b
            if a < 0 or b > duration + 0.025 or b <= a or after < 0.16:
                continue
            if first and (before < 0.07 or not (_STOP.search(words[first - 1]["text"]) or before >= 0.23)):
                continue
            # If the ASR omitted punctuation entirely, retain only an exact reference match with
            # an independently detected voice ending and a long gap. A comma alone is ambiguous.
            voice_end = speech_tail(activity, a, b, nxt)
            if not _STOP.search(span[-1]["text"]) and not (
                span[-1]["text"][-1].isalnum() and similarity == 1 and after >= 0.30 and voice_end is not None
            ):
                continue
            avg_prob = float(np.mean([w["probability"] for w in span]))
            if avg_prob < 0.73 or span[-1]["probability"] < 0.55:
                continue
            start = round(max(0, a - min(0.12, max(0, before) * 0.60)), 3)
            cut = quiet_end(levels, step, a, b, nxt)
            if cut is None and voice_end is None:
                continue
            if cut:
                end, decay = cut
                boundary = "quiet audio tail"
            else:
                end, decay = voice_end, None
                boundary = "voice stops; background continues"
            if voice_end is not None:
                end = max(end, voice_end)
            if end - start >= 12 or end <= start:
                continue
            claimed.update(range(first, last + 1))
            score = 3 * similarity + avg_prob + min(0.6, after) + 0.25 * min(max(before, 0), 0.5)
            lines.append(
                dict(
                    start=start,
                    end=end,
                    text=text,
                    reference=clause,
                    duration=round(end - start, 3),
                    end_gap=round(after, 3),
                    decay_db=decay,
                    boundary=boundary,
                    word_confidence=round(avg_prob, 3),
                    match=round(similarity, 3),
                    score=round(score, 3),
                )
            )
    unique = {(x["start"], x["end"]): x for x in lines}
    return sorted(unique.values(), key=lambda x: x["start"])
