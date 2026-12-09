"""Place one complete indexed line and one recorded hook over two indexed builds."""

import json
import math
import os
import re
import tempfile
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import butter, sosfilt

import catalog
from audition_live import Clip, SECOND_TAKE_BEAT, live_resources, write_set
from dj_blend import RATE, executable, read_excerpt, sample
from library_index import query, read, restore, stamp
from stem_render import _warp


def select(rows, selector):
    """A title, filename or line substring; @m:ss.sss selects one of several hits in the same file."""
    hint = selector.strip()
    match = re.search(r"@(\d+:)?(\d+(?:\.\d+)?)$", hint)
    start = None
    if match:
        start = 60 * int((match[1] or "0:")[:-1]) + float(match[2])
        hint = hint[: match.start()].strip()

    def matches(r):
        text = " ".join(
            (r["title"], r["file"], r.get("text", ""), r.get("reference", ""))
        )
        return hint.casefold() in text.casefold() and (
            start is None or abs(r["start"] - start) < 0.001
        )

    hits = [r for r in rows if matches(r)]
    if not hint or len(hits) != 1:
        examples = "; ".join(f"{r['title']}@{stamp(r['start'])}" for r in hits[:8])
        raise ValueError(
            f"Expected one indexed cue for {selector!r}, found {len(hits)}. {examples}"
        )
    return hits[0]


def make_plan(db, index_dir, speech, build_a, build_b, riff, bpm):
    if not math.isfinite(bpm) or not 40 <= bpm <= 240:
        raise ValueError("Use a session tempo between 40 and 240 BPM.")
    music_files, music_rows = query(db, index_dir, "music")
    voice_files, voice_rows = query(db, index_dir, "speech")
    pinned = {r["sha"]: r for r in read(index_dir / "scope.json")["music"]}
    music_by_file = {r["file"]: r for r in music_files}

    def passage(key):
        row = select(music_rows, key)
        entry = music_by_file[row["file"]]
        bars = catalog.load_payload(db, entry["id"])["bars"]
        ten = [
            b for b in bars if row["first_bar"] <= b["bar"] <= row["clear_through_bar"]
        ]
        if row["meter"] != 4 or len(ten) != 10:
            raise ValueError(
                f"Comparison needs eight build bars and two drop bars in 4/4: {row['title']}"
            )
        marks = [b["start"] for b in ten] + [ten[-1]["end"]]
        if (
            marks[0] != row["start"]
            or marks[8] != row["drop"]
            or marks[-1] != row["end"]
        ):
            raise ValueError(
                f"The stored bar map and cue bounds disagree for {row['title']}."
            )
        return dict(
            file=row["file"],
            sha=entry["sha"],
            title=row["title"],
            bars=marks,
            first_bar=row["first_bar"],
            drop_bar=row["drop_bar"],
            shape=row["build"],
            uncertain=row["uncertain"],
            approximate=row["ordinal_uncertain"],
            note=row["downbeat_note"],
            stems=pinned[entry["sha"]]["stems"],
        )

    builds = [passage(build_a), passage(build_b)]
    if (builds[0]["sha"], builds[0]["bars"]) == (builds[1]["sha"], builds[1]["bars"]):
        raise ValueError("Select two distinct build passages.")
    hook = passage(riff or build_a)
    voice = select(voice_rows, speech)
    source = next(e for e in voice_files if e["file"] == voice["file"])
    carrier = dict(file=voice["file"], sha=source["sha"], role="original")
    with closing(catalog.connect(db)) as c:
        rows = c.execute(
            "SELECT l.path,s.stem_recording FROM stems s JOIN locations l "
            "ON l.recording=s.stem_recording WHERE s.source_recording=? AND s.stem='vocals' "
            "ORDER BY s.separator,l.path",
            (source["sha"],),
        ).fetchall()
    for path, sha in rows:
        if (
            Path(path).is_file()
            and abs(sf.info(path).duration - source["duration"]) < 0.18
        ):
            carrier = dict(file=path, sha=sha, role="isolated vocals")
            break
    length = voice["end"] - voice["start"]
    beat = 60 / bpm
    voice_beat = 32 - 0.125 - length / beat
    if voice_beat < 0:
        raise ValueError(
            "The complete line will not fit inside an eight-bar build at this tempo."
        )
    return dict(
        bpm=bpm,
        builds=builds,
        hook=hook,
        voice=dict(
            file=voice["file"],
            sha=source["sha"],
            start=voice["start"],
            end=voice["end"],
            text=voice["text"],
            carrier=carrier,
            beat=voice_beat,
        ),
        pickup_beats=min(2.0, length / beat * 0.65),
    )


def grid_note(p):
    if p["uncertain"]:
        return "UNCERTAIN DOWNBEAT: " + p["note"]
    if p["approximate"]:
        return "locally steady downbeat; approximate source bar numbers"
    return "locally steady downbeat estimate"


def description(p):
    times = p["bars"]
    return (
        f"{Path(p['file']).name} | {stamp(times[0])} to {stamp(times[-1])}, drop {stamp(times[8])} | "
        f"build bars {p['first_bar']}-{p['drop_bar'] - 1}, drop bars {p['drop_bar']}-{p['drop_bar'] + 1} | "
        f"{grid_note(p)}"
    )


def plan_text(plan):
    bpm = plan["bpm"]
    voice = plan["voice"]
    hook = plan["hook"]
    pickup = plan["pickup_beats"]
    first = hook["bars"][8] - (hook["bars"][8] - hook["bars"][7]) * pickup / 4
    return "\n".join(
        [
            f"Tempo {bpm:g} BPM, 4/4. Each preview has eight build bars and two drop bars.",
            f'Voice  "{voice["text"]}" | {Path(voice["file"]).name} {stamp(voice["start"])} to {stamp(voice["end"])}',
            f"Voice starts at {stamp(voice['beat'] * 60 / bpm)} in both takes. Playback stays at recorded speed.",
            f"Hook  {Path(hook['file']).name} {stamp(first)} to {stamp(hook['bars'][-1])} | {grid_note(hook)}",
            f"Hook pickup at {stamp((32 - pickup) * 60 / bpm)}, drop at {stamp(32 * 60 / bpm)}, end at {stamp(40 * 60 / bpm)}.",
            "A  " + description(plan["builds"][0]),
            "B  " + description(plan["builds"][1]),
        ]
    )


def rubberband():
    configured = os.environ.get("DJ_MIX_RUBBERBAND") or executable("rubberband")
    if configured:
        return configured
    bundled = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "dj-mix/tools"
    found = next(bundled.glob("rubberband*/**/rubberband.exe"), None)
    if found is None:
        raise ValueError(
            "Set DJ_MIX_RUBBERBAND to the installed Rubber Band executable."
        )
    return str(found)


def _amp(db):
    return 10 ** (db / 20)


def _level(audio, reference, db):
    rms = np.sqrt(np.mean(np.square(reference, dtype=np.float64)))
    return audio * min(_amp(18), _amp(db) / max(rms, 1e-8))


def _edges(audio, ms_in=4, ms_out=18):
    for segment, ms in ((audio, ms_in), (audio[::-1], ms_out)):
        n = min(sample(ms / 1000), len(audio))
        if n:
            segment[:n] *= np.linspace(0, 1, n, dtype=np.float32)[:, None]
    return audio


def _curve(audio, beats, points):
    anchors, db = zip(*points)
    return audio * _amp(np.interp(beats, anchors, db)).astype(np.float32)[:, None]


def _source_audio(db, stem, first, frames):
    return read_excerpt(restore(db, stem), first, frames)


def _warp_pair(db, p, groups, src_marks, beats, bpm, engine, work, start_beat=0):
    first = src_marks[0]
    frames = sample(src_marks[-1] - first)
    channels = []
    for roles in groups:
        x = _source_audio(db, p["stems"][roles[0]], first, frames)
        for role in roles[1:]:
            x += _source_audio(db, p["stems"][role], first, frames)
        channels.append(x)
    origin = sample(start_beat * 60 / bpm)
    anchors = [
        (sample(s - first), sample((start_beat + b) * 60 / bpm) - origin)
        for s, b in zip(src_marks, beats, strict=True)
    ]
    left, right, _, _, _ = _warp(channels, anchors, anchors[-1][1], engine, work)
    return left, right


def _asset(folder, name, pcm):
    relative = "Samples/Imported/" + name + ".wav"
    if not len(pcm) or not np.isfinite(pcm).all():
        raise ValueError(f"Invalid clip audio for {name}")
    sf.write(folder / relative, pcm, RATE, subtype="FLOAT")
    return relative


def _shared(db, plan, folder, engine, work):
    bpm, voice, hook, pickup = (
        plan["bpm"],
        plan["voice"],
        plan["hook"],
        plan["pickup_beats"],
    )
    beat = 60 / bpm
    spoken = _source_audio(
        db, voice["carrier"], voice["start"], sample(voice["end"] - voice["start"])
    )
    spoken = sosfilt(
        butter(2, 76, fs=RATE, btype="highpass", output="sos"), spoken, axis=0
    ).astype("float32")
    spoken = _edges(_level(spoken, spoken, -18), ms_in=4, ms_out=16)
    if np.max(np.abs(spoken)) < 0.001:
        raise ValueError("The indexed speech range contains no usable voice.")
    voice_ref = f"{voice['file']} | {stamp(voice['start'])} to {stamp(voice['end'])} | {voice['carrier']['role']}"
    clips = [
        Clip(
            "Voice",
            voice["text"],
            _asset(folder, "Shared voice", spoken),
            voice["beat"],
            voice_ref,
        )
    ]
    marks = hook["bars"]
    start = marks[8] - (marks[8] - marks[7]) * pickup / 4
    hook_src = [start, *marks[8:]]
    lead, bass = _warp_pair(
        db,
        hook,
        [("other",), ("bass",)],
        hook_src,
        [0, pickup, pickup + 4, pickup + 8],
        bpm,
        engine,
        work,
        start_beat=32 - pickup,
    )
    # Use one shared media file per element for both takes. The pickup and the full riff stay editable.
    split = sample(32 * beat) - sample((32 - pickup) * beat)
    full_length = sample(40 * beat) - sample(32 * beat)
    lead = _level(lead, lead[split:], -19)
    lead_in = _edges(_level(lead[:split].copy(), lead[split:], -25), ms_out=3)
    riff = _edges(lead[split : split + full_length].copy(), ms_in=2, ms_out=32)
    low = _edges(bass[split : split + full_length].copy(), ms_in=2, ms_out=32)
    # Keep a quiet bass stem in proportion to its recorded level rather than amplifying separator bleed.
    low *= min(_amp(9), _amp(-21) / max(float(np.sqrt(np.mean(low**2))), 1e-8))
    annotation = f"{hook['file']} | {grid_note(hook)}"
    for lane, name, data, at, a, b in [
        ("Guitar or hook", "Riff pickup", lead_in, 32 - pickup, start, marks[8]),
        ("Guitar or hook", "Open riff", riff, 32, marks[8], marks[-1]),
        ("Hook bass", "Hook bass", low, 32, marks[8], marks[-1]),
    ]:
        clips.append(
            Clip(
                lane,
                name,
                _asset(folder, name, data),
                at,
                f"{annotation} | {stamp(a)} to {stamp(b)}",
            )
        )
    return clips


def _build_clips(db, plan, build, letter, folder, engine, work):
    bpm = plan["bpm"]
    drums, harmony = _warp_pair(
        db,
        build,
        [("drums",), ("bass", "other")],
        build["bars"],
        range(0, 41, 4),
        bpm,
        engine,
        work,
    )
    beat = 60 / bpm
    beats = np.arange(len(drums)) / (RATE * beat)
    drop = sample(32 * beat)
    pickup = 32 - plan["pickup_beats"]
    speech = plan["voice"]["beat"]
    drums = _level(drums, drums[drop:], -17)
    drums = _curve(drums, beats, [(0, -3), (16, -1), (31.5, -2), (31.92, -8), (32, 0)])
    harmony = _level(harmony, harmony[: sample(20 * beat)], -20.5)
    # Pass the harmonic lead to the guitar. This leaves the actual incoming drum hit exposed at the drop.
    handoff = max(speech, pickup - 0.45)
    harmony = _curve(
        harmony,
        beats,
        [(0, -2), (max(0, speech - 3), 0), (speech, -4), (handoff, -5), (pickup, -85)],
    )
    tone_end = sample(pickup * beat)
    note = description(build)
    clips = []
    for lane, tag, data, at in [
        ("Drums", "Build drums", _edges(drums[:drop].copy(), ms_out=2), 0),
        ("Drums", "Drop drums", _edges(drums[drop:].copy(), ms_in=1, ms_out=32), 32),
        (
            "Build instruments",
            "Build instruments",
            _edges(harmony[:tone_end].copy(), ms_out=12),
            0,
        ),
    ]:
        clips.append(
            Clip(
                lane,
                f"{letter}  {tag}",
                _asset(folder, f"{letter} - {tag}", data),
                at,
                note,
            )
        )
    return clips


def _live_frame(beat, bpm):
    # Live starts an unwarped clip on the first sample at or after the absolute Arrangement beat.
    return math.ceil(beat * 60 / bpm * RATE)


def _mix(folder, clips, bpm, start_beat):
    origin = _live_frame(start_beat, bpm)
    length = _live_frame(start_beat + 40, bpm) - origin
    master = np.zeros((length, 2), dtype=np.float64)
    for clip in clips:
        pcm, sr = sf.read(folder / clip.media, dtype="float32", always_2d=True)
        at = _live_frame(start_beat + clip.beat, bpm) - origin
        if sr != RATE or pcm.shape[1] != 2 or at < 0 or at + len(pcm) > length + 1:
            raise ValueError(f"Clip does not fit on the preview timeline: {clip.name}")
        n = min(len(pcm), length - at)
        master[at : at + n] += pcm[:n]
    return master


def render(db, plan, out, resources):
    from automix_scorecard import loudness

    out = Path(out).resolve()
    if out.exists():
        raise FileExistsError(
            f"Choose a new project folder to preserve the existing files at {out}."
        )
    resources = live_resources(resources)
    engine = rubberband()
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".audition-", dir=out.parent) as tmp:
        work = Path(tmp)
        folder = work / "project"
        (folder / "Samples/Imported").mkdir(parents=True)
        shared = _shared(db, plan, folder, engine, work)
        takes, mixes = [], []
        for letter, build, start in zip(
            "AB", plan["builds"], (0, SECOND_TAKE_BEAT), strict=True
        ):
            clips = shared + _build_clips(db, plan, build, letter, folder, engine, work)
            mix = _mix(folder, clips, plan["bpm"], start)
            mixes.append(mix)
            temp_mix = work / f"raw-{letter}.wav"
            sf.write(temp_mix, mix, RATE, subtype="FLOAT")
            measured = loudness(temp_mix)
            if not all(math.isfinite(measured[k]) for k in ("lufs", "true_peak")):
                raise ValueError(f"Cannot level-match take {letter}")
            label = f"{letter} - {build['title']}"
            flag = (
                "CHECK DOWNBEAT"
                if build["uncertain"]
                else ("approx. bars" if build["approximate"] else "tracked")
            )
            # Both locators make grid uncertainty visible, including when only the absolute source bars drift.
            takes.append(
                dict(
                    letter=letter,
                    beat=start,
                    clips=clips,
                    label=label,
                    drop_label=f"{letter} drop {stamp(build['bars'][8])} ({flag})",
                    annotation=description(build),
                    before=measured,
                )
            )
        target = min(
            -15.0,
            *(t["before"]["lufs"] - t["before"]["true_peak"] - 1.35 for t in takes),
        )
        for t, mix in zip(takes, mixes, strict=True):
            t["gain"] = float(_amp(target - t["before"]["lufs"]))
            wav = folder / f"Preview {t['letter']}.wav"
            sf.write(wav, mix * t["gain"], RATE, subtype="PCM_24")
            t["wav"] = wav.name
            t["measured"] = loudness(wav)
            if (
                t["measured"]["true_peak"] > -1.0
                or abs(t["measured"]["lufs"] - target) > 0.21
            ):
                raise ValueError(
                    f"{wav.name} missed its common loudness or true-peak target: {t['measured']}"
                )
        if abs(takes[0]["measured"]["lufs"] - takes[1]["measured"]["lufs"]) > 0.201:
            raise ValueError("The two previews differ by more than 0.2 LU.")
        write_set(folder, out, resources, plan["bpm"], takes)
        manuscript = plan_text(plan) + "\n\n"
        for t in takes:
            manuscript += (
                f"{t['label']} | Live bars {1 + t['beat'] // 4} through {10 + t['beat'] // 4}, "
                f"drop on bar {9 + t['beat'] // 4} | {t['wav']} | {t['measured']['lufs']:.1f} LUFS, "
                f"{t['measured']['true_peak']:.1f} dBTP\n"
            )
        (folder / "Cue sheet.txt").write_text(manuscript, encoding="utf-8")
        receipt = dict(
            plan=plan,
            sample_rate=RATE,
            target_lufs=target,
            takes=[dict(t, clips=[asdict(c) for c in t["clips"]]) for t in takes],
        )
        (folder / "Comparison.json").write_text(
            json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        folder.rename(out)
    return out


def run(db, folder, args):
    if not args.plan_only and args.out is None:
        raise ValueError("--out is required when rendering a comparison.")
    plan = make_plan(
        db, folder, args.speech, args.build_a, args.build_b, args.riff, args.bpm
    )
    print(plan_text(plan), flush=True)
    if not args.plan_only:
        print(render(db, plan, args.out, args.live_resources))
