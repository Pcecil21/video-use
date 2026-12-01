"""Compose repeatable original patterns and render three aligned beds with Csound."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import math
import random
import re
import shutil
import subprocess
import tempfile

import numpy as np
import soundfile as sf


SAMPLE_RATE = 48_000
PITCH_CLASSES = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")
STYLES = {
    "house": (124, "A minor", 0.08, ["rounded four-on-the-floor kick", "layered clap", "swinging hats", "syncopated sub bass", "filtered chord stabs"]),
    "techno": (138, "F minor", 0.02, ["short saturated kick", "metallic percussion", "rolling low bass", "filtered minor ostinato", "noise builds"]),
    "trance": (140, "E minor", 0.00, ["firm four-on-the-floor kick", "bright open hats", "offbeat bass", "detuned stereo pads", "echoed arpeggios"]),
    "open-format": (96, "D minor", 0.15, ["syncopated kick", "layered backbeat", "shuffled hats", "808-style bass", "soft electric-key chords"]),
}
STYLE_ALIASES = {
    "club": "house", "edm": "house", "deep-house": "house", "tech-house": "house",
    "vocal-house": "house", "melodic-techno": "techno", "uplifting-trance": "trance",
    "hip-hop": "open-format", "hiphop": "open-format", "pop": "open-format",
    "party": "open-format", "trap": "open-format", "openformat": "open-format",
}
BASS_PATTERNS = {
    "house": ((0.5, 0.42), (1.25, 0.45), (2.5, 0.47), (3.25, 0.62)),
    "techno": ((0.5, 0.36), (1.5, 0.36), (2.5, 0.36), (3.5, 0.35)),
    "trance": ((0.5, 0.39), (1.5, 0.39), (2.5, 0.39), (3.5, 0.39)),
    "open-format": ((0, 0.93), (1.5, 0.62), (2.75, 1.02)),
}


def _integer(value, label, minimum, maximum):
    if isinstance(value, bool) or not re.fullmatch(r"-?\d+", str(value)):
        raise ValueError(f"{label} must be an integer")
    number = int(value)
    if not minimum <= number <= maximum:
        raise ValueError(f"{label} must be between {minimum} and {maximum}")
    return number


def _key(value):
    match = re.fullmatch(r"\s*([a-g])([#b♯♭]?)\s*(major|minor|maj|min|m)?\s*", value, re.I)
    if not match:
        raise ValueError("Use a key such as A minor or F# major")
    note, accidental, mode = match.groups()
    semitone = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}[note.upper()]
    if accidental:
        semitone += 1 if accidental in ("#", "♯") else -1
    minor = mode != "M" and (mode or "").lower() in ("minor", "min", "m")
    return semitone % 12, "minor" if minor else "major"


def beat_plan(options: dict) -> dict:
    """Choose the arrangement before synthesizing any sounds; bar positions are zero-based."""
    style = re.sub(r"[\s_]+", "-", str(options.get("style") or "house").lower().strip())
    style = STYLE_ALIASES.get(style, style)
    if style not in STYLES:
        raise ValueError(f"Unknown beat style {style!r}. Choose house, techno, trance, or open-format.")
    default_tempo, default_key, swing, palette = STYLES[style]
    bpm = float(default_tempo if options.get("bpm") is None else options["bpm"])
    if not 55 <= bpm <= 210:
        raise ValueError("Beat tempo must be between 55 and 210 BPM")
    root, mode = _key(str(options.get("key") or default_key))
    bars = _integer(32 if options.get("bars") is None else options["bars"], "Bars", 1, 256)
    loop_bars = _integer(4 if options.get("loop_bars") is None else options["loop_bars"], "Loop bars", 1, 32)
    seed = _integer(1079 if options.get("seed") is None else options["seed"], "Seed", 0, 2**32 - 1)
    if bars < 8:
        arrangement = [("Groove", bars)]
    elif bars < 16:
        arrangement = [("Intro", 2), ("Groove", bars - 4), ("Outro", 2)]
    else:
        edge, break_length = (4, 2) if bars < 32 else (8, 4)
        room = bars - 2 * (edge + break_length)
        arrangement = [("Intro", edge), ("Groove", room // 2), ("Breakdown", break_length),
                       ("Build", break_length), ("Peak", room - room // 2), ("Outro", edge)]
    sections = []
    first_bar = 0
    for name, size in arrangement:
        sections.append({"name": name, "first_bar": first_bar, "bars": size})
        first_bar += size
    return {"bpm": bpm, "key": f"{PITCH_CLASSES[root]} {mode}", "meter": 4,
            "duration": round(bars * 240 / bpm * SAMPLE_RATE) / SAMPLE_RATE,
            "palette": list(palette), "sections": sections, "bars": bars, "loop_bars": loop_bars,
            "seed": seed, "style": style, "swing": swing}


@dataclass(frozen=True)
class Event:
    instrument: int
    start: float
    duration: float
    amplitude: float
    frequency: float
    pan: float
    color: float
    noise_seed: float

    def score_line(self):
        numbers = (self.start, self.duration, self.amplitude, self.frequency,
                   self.pan, self.color, self.noise_seed)
        values = " ".join(f"{v:.9f}" for v in numbers)
        return f"i {self.instrument} {values}"


def _frequency(midi):
    return 440 * 2 ** ((midi - 69) / 12)


def _compose(plan, loop):
    style = plan["style"]
    root, mode = _key(plan["key"])
    tonic = 36 + root if root <= 5 else 24 + root
    scale = (0, 2, 3, 5, 7, 8, 10) if mode == "minor" else (0, 2, 4, 5, 7, 9, 11)
    progression = (0, 5, 2, 6) if mode == "minor" else (0, 4, 5, 3)
    if style == "techno":
        progression = (0, 0, 0, 3)
    beat = 60 / plan["bpm"]
    groove = plan.get("swing", STYLES[style][2])
    rng = random.Random(plan["seed"])
    events = {"drums": [], "bass": [], "music": []}
    total_bars = plan["loop_bars"] if loop else plan["bars"]
    sections = [{"name": "Groove", "first_bar": 0, "bars": total_bars}] if loop else plan["sections"]

    def note(bus, instrument, position, length, volume, frequency=440.0, pan=0.5, color=2000.0):
        deadline = total_bars * 4
        if not loop:
            length = min(length, (deadline - position) * beat - 0.01)
        if length < (0.15 if instrument == 1 else 0.025):
            return
        events[bus].append(Event(instrument, round(position * beat * SAMPLE_RATE) / SAMPLE_RATE,
                                 length, volume, frequency, pan, color, rng.uniform(0.05, 0.95)))

    for section in sections:
        name = section["name"]
        for index in range(section["bars"]):
            bar = section["first_bar"] + index
            time = 4 * bar
            final = index == section["bars"] - 1
            reduced = name in ("Intro", "Outro")
            drum_break = name == "Breakdown" or (name == "Build" and final)
            chord_degree = progression[(bar // 2) % 4]
            bass_note = tonic + scale[chord_degree]
            chord = []
            for step in (0, 2, 4, 6):
                degree = chord_degree + step
                chord.append(tonic + 24 + scale[degree % 7] + 12 * (degree // 7))
            # Put upper extensions in the middle register to retain a consistent voicing.
            chord = [pitch - 12 if pitch > tonic + 39 else pitch for pitch in chord]
            kick_steps = (0, 1.5, 2.75) if style == "open-format" else (0, 1, 2, 3)
            if style == "open-format" and bar % 2:
                kick_steps = (0, 0.75, 2, 2.75)
            if not drum_break:
                for step in kick_steps:
                    note("drums", 1, time + step, 0.32 if style == "techno" else 0.38,
                         (0.52 if reduced else 0.62) * rng.uniform(0.94, 1.02),
                         49 if style != "techno" else 46, color=0.75 if style == "techno" else 0.40)
            if not drum_break or name == "Build":
                for step in (1, 3):
                    note("drums", 2, time + step + (0.012 if style == "open-format" else 0), 0.18,
                         (0.30 if style == "open-format" else 0.23) * rng.uniform(0.85, 1.04), color=2700)
            if name != "Breakdown":
                for division in range(8 if reduced else 16):
                    steps = 8 if reduced else 16
                    if steps == 16 and division % 2 and rng.random() < 0.38:
                        continue
                    step = division * 4 / steps
                    swung = step + (groove if division % 2 else 0)
                    open_hat = step % 1 == 0.5 and style != "open-format"
                    power = (0.20 if open_hat else 0.113) * rng.uniform(0.59, 1.10)
                    if name == "Build":
                        power *= 0.95 + 0.23 * (index + 1) / section["bars"]
                    note("drums", 3, time + swung, 0.16 if open_hat else 0.054,
                         power, pan=rng.uniform(0.23, 0.77), color=rng.uniform(5400, 8200))
            if not reduced and not drum_break:
                for step in ((0.75, 2.25, 3.5) if style in ("house", "techno") else (1.75, 3.75)):
                    note("drums", 4, time + step + groove * 0.4, 0.13, rng.uniform(0.08, 0.14),
                         _frequency(bass_note + (19 if step < 2 else 24)), rng.uniform(0.17, 0.83), 1200)
            if name == "Build" and final:
                for step in (0.5, 1.5, 2.25, 2.75, 3.25, 3.5, 3.75):
                    note("drums", 2, time + step, 0.12, 0.08 + step * 0.036, color=2300 + step * 390)
                note("music", 23, time, beat * 4, 0.11, color=3300)
            elif not reduced and not drum_break and bar % 4 == 3:
                for step in (3.25, 3.75):
                    note("drums", 4, time + step, 0.10, 0.12, _frequency(bass_note + 24), 0.7, 1200)

            if not drum_break and (not reduced or (name == "Intro" and index >= section["bars"] // 2)):
                for index_note, (step, length) in enumerate(BASS_PATTERNS[style]):
                    variation = scale[(chord_degree + 4) % 7] - scale[chord_degree]
                    pitch = bass_note + (variation if index_note == 3 and bar % 2 else 0)
                    color = {"house": 950, "techno": 780, "trance": 1500, "open-format": 340}[style]
                    note("bass", 11, time + step + (groove * 0.3 if index_note % 2 else 0), beat * length,
                         0.30 * rng.uniform(0.90, 1.02), _frequency(pitch), color=color)

            if reduced:
                continue
            if style in ("trance", "open-format") or name in ("Breakdown", "Build"):
                if bar % 2 == 0 or index == 0:
                    sustain = beat * (3.72 if final or total_bars == 1 else 7.6)
                    for pitch in chord[:3]:
                        note("music", 21, time, sustain, 0.085, _frequency(pitch),
                             color=1300 if style == "open-format" else 1700)
            if style == "trance" or style == "techno":
                steps = (0.5, 1.25, 1.75, 2.5, 3.0, 3.5) if style == "trance" else (0.75, 1.5, 2.25, 3.75)
                for i, step in enumerate(steps):
                    pitch = chord[(i * 3 + bar % 2) % len(chord)]
                    if style == "trance" and i % 3 == 2:
                        pitch += 12
                    note("music", 22, time + step, 0.31, rng.uniform(0.08, 0.13), _frequency(pitch),
                         0.30 if i % 2 else 0.67, color=3300 if style == "trance" else 2450)
                    if i % 2 == 0:
                        note("music", 22, time + step + 0.75, 0.27, 0.045, _frequency(pitch), 0.8, 1800)
            elif style == "house":
                for step in (0.75, 2.5 if bar % 2 else 2.25, 3.5):
                    for index_note, pitch in enumerate(chord[:3]):
                        note("music", 22, time + step + index_note * 0.008, 0.34,
                             rng.uniform(0.055, 0.076), _frequency(pitch), 0.27 + 0.21 * index_note, 2600)
            else:
                for step, pitch in zip((0.5, 1.75, 3.25), chord[1:]):
                    note("music", 22, time + step + groove * 0.5, 0.41, rng.uniform(0.055, 0.097),
                         _frequency(pitch + 12), rng.uniform(0.24, 0.76), 1700)
    return events


_ORCHESTRA = r"""
sr = 48000
ksmps = 16
nchnls = 2
0dbfs = 1
giSine ftgen 0, 0, 65536, 10, 1

instr 1
  aFreq expseg p5 * 3.2, .024, p5 * 1.25, .106, p5, p3 - .130, p5 * .93
  aBody oscili 1, aFreq, giSine
  aKnock oscili 1, aFreq * 2.06, giSine
  aGrain rand 1, p8, 1
  aClick butterbp aGrain, 2030, 2500
  aClickEnv expon 1, .038, .0001
  aEnv transeg 0, .002, 0, 1, p3 - .002, -8, 0
  aSignal = tanh(aBody * (1.25 + p7 * .4) + aKnock * .16) * aEnv + aClick * aClickEnv * .11
  aSignal butterhp aSignal, 29
  outs aSignal * p4 * .7071, aSignal * p4 * .7071
endin

instr 2
  aNoise rand 1, p8, 1
  aWide rand 1, frac(p8 + .359), 1
  aClap butterbp aNoise, p7, 2900
  aSides butterbp aWide, 3800, 5600
  aBuzz oscili .15, 171, giSine
  aEnv linseg 0, .002, 1, .012, .31, .004, .91, .013, .21, .005, .70, p3 - .036, 0
  aBodyEnv expseg 1, .053, .001, p3 - .053, .00001
  aMiddle = aClap * aEnv + aBuzz * aBodyEnv
  outs (aMiddle + aSides * aEnv * .28) * p4 * .7071, (aMiddle - aSides * aEnv * .19) * p4 * .7071
endin

instr 3
  aNoise rand 1, p8, 1
  aMetal oscili .19, 6137 * (.92 + p8 * .14), giSine
  aHigh butterbp aNoise + aMetal, p7, 5100
  aEnv transeg 0, .001, 0, 1, p3 - .001, -6, 0
  aSignal = aHigh * aEnv * p4
  outs aSignal * sqrt(1 - p6), aSignal * sqrt(p6)
endin

instr 4
  aPitch expseg p5 * 2.2, .013, p5, p3 - .013, p5 * .9
  aTone oscili 1, aPitch, giSine
  aOver oscili .22, aPitch * 2.41, giSine
  aNoise rand .20, p8, 1
  aBand butterbp aTone + aOver + aNoise, p7, 1800
  aEnv transeg 0, .002, 0, 1, p3 - .002, -6, 0
  aSignal = (aBand * .60 + aTone * .40) * aEnv * p4
  outs aSignal * sqrt(1 - p6), aSignal * sqrt(p6)
endin

instr 11
  aSub oscili .84, p5, giSine
  aSaw vco2 .31, p5
  kShade expseg p7 * 1.3, p3, p7 * .44
  aBuzz butterlp aSaw, kShade
  aBody butterhp aSub + aBuzz, 25
  aEnv transeg 0, .006, 0, 1, p3 * .72 - .006, -2, .66, p3 * .28, -4, 0
  aSignal = tanh(aBody * 1.45) * aEnv * p4
  outs aSignal * .7071, aSignal * .7071
endin

instr 21
  kWave oscili .0012, .27 + .07 * p8, giSine
  aL vco2 .72, p5 * (1.003 + kWave)
  aR vco2 .72, p5 * (.997 - kWave)
  aTone oscili .24, p5, giSine
  kShade expseg p7 * .56, p3 * .45, p7, p3 * .55, p7 * .45
  aPadL butterlp aL + aTone, kShade
  aPadR butterlp aR + aTone, kShade * .91
  aEnv linseg 0, p3 * .18, 1, p3 * .53, .84, p3 * .29, 0
  outs aPadL * aEnv * p4, aPadR * aEnv * p4
endin

instr 22
  aModEnv expseg 2.1, p3, .13
  aMod oscili aModEnv * p5, p5 * 2, giSine
  aTone oscili .72, p5 + aMod, giSine
  aTeeth vco2 .27, p5 * 1.002
  kShade expseg p7, p3, p7 * .18
  aKey butterlp aTone + aTeeth, kShade
  aEnv transeg 0, .008, 0, 1, p3 - .008, -5, 0
  aSignal = aKey * aEnv * p4
  outs aSignal * sqrt(1 - p6), aSignal * sqrt(p6)
endin

instr 23
  aNoise rand 1, p8, 1
  aWide rand 1, frac(p8 + .239), 1
  kPitch expon 230, p3, p7
  aL butterbp aNoise, kPitch, kPitch * .77
  aR butterbp aWide, kPitch * 1.1, kPitch * .83
  aEnv transeg 0, p3 * .94, 4, 1, p3 * .06, -4, 0
  outs aL * aEnv * p4, aR * aEnv * p4
endin
"""


def _render_bus(csound, work, output, events, duration):
    score = "\n".join(event.score_line() for event in sorted(events, key=lambda e: e.start))
    script = ("<CsoundSynthesizer>\n<CsOptions>\n</CsOptions>\n<CsInstruments>\n"
              f"{_ORCHESTRA}\n</CsInstruments>\n<CsScore>\n{score}\nf 0 {duration:.9f}\n"
              "e\n</CsScore>\n</CsoundSynthesizer>\n")
    (work / "render.csd").write_text(script, encoding="ascii")
    command = [csound, "-d", "-m0", "--sample-accurate", "--format=wav:float", "-o", output.name, "render.csd"]
    try:
        result = subprocess.run(command, cwd=work, capture_output=True, text=True, errors="replace",
                                timeout=max(120, duration * 3))
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Csound exceeded the offline render time limit") from exc
    if result.returncode or not output.is_file():
        diagnostic = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", result.stderr or result.stdout)
        raise RuntimeError(f"Csound could not render {output.stem}: {diagnostic[-1800:].strip()}")


def _duck(length, kicks, first_sample, bpm, depth):
    """One sidechain envelope per stem, calculated from the rendered kick onsets."""
    samples = np.ones(length, dtype=np.float32)
    attack = round(0.004 * SAMPLE_RATE)
    release = round(min(0.23, 0.45 * 60 / bpm) * SAMPLE_RATE)
    x = np.linspace(0, 1, release, dtype=np.float32)
    recovery = 1 - depth * (1 - x) ** 2
    curve = np.concatenate((np.linspace(1, 1 - depth, attack, endpoint=False, dtype=np.float32), recovery))
    for event in kicks:
        start = round(event.start * SAMPLE_RATE) - first_sample - attack
        lo, hi = max(0, start), min(length, start + len(curve))
        if lo < hi:
            np.minimum(samples[lo:hi], curve[lo - start:hi - start], out=samples[lo:hi])
    return samples


def render_beds(plan, folder: Path, csound: str, *, loop=False) -> dict[str, Path]:
    """Return stereo floating-point WAVs with the same exact 48 kHz sample clock."""
    resolved = beat_plan(plan)
    if plan.get("meter") != 4:
        raise ValueError("The beat renderer expects four beats per bar")
    swing = float(plan.get("swing", resolved["swing"]))
    if not 0 <= swing <= 0.20:
        raise ValueError("Swing must be between 0 and 0.20 beats")
    resolved["swing"] = swing
    if not loop:
        sections = []
        next_bar = 0
        for section in plan["sections"]:
            if section["name"] not in {"Intro", "Groove", "Breakdown", "Build", "Peak", "Outro"}:
                raise ValueError(f"Unknown section {section['name']!r}")
            if section["first_bar"] != next_bar:
                raise ValueError("Beat sections must be consecutive and start at bar zero")
            bars = _integer(section["bars"], "Section bars", 1, 256)
            sections.append({"name": section["name"], "first_bar": next_bar, "bars": bars})
            next_bar += bars
        if next_bar != resolved["bars"]:
            raise ValueError("Beat sections do not cover the requested arrangement length")
        resolved["sections"] = sections
    plan = resolved
    executable = shutil.which(str(csound))
    if not executable:
        raise ValueError("Csound was not found. Run the Windows setup or supply the Csound executable path.")
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    tracks = _compose(plan, loop)
    frames = round((plan["loop_bars"] if loop else plan["bars"]) * 240 / plan["bpm"] * SAMPLE_RATE)
    period = frames / SAMPLE_RATE
    cycles, offset = (3, frames) if loop else (1, 0)
    paths = {}
    # Start a full period early so the exported loop opens with tails from the preceding bar.
    repeat = {bus: [replace(event, start=event.start + cycle * period) for cycle in range(cycles) for event in events]
              for bus, events in tracks.items()}
    kicks = [event for event in repeat["drums"] if event.instrument == 1]
    with tempfile.TemporaryDirectory(prefix="dj-beats-") as scratch:
        work = Path(scratch)
        for bus, events in repeat.items():
            raw = work / f"{bus}.wav"
            _render_bus(str(Path(executable).resolve()), work, raw, events, cycles * period + 0.025)
            with sf.SoundFile(raw) as source:
                if source.samplerate != SAMPLE_RATE or source.channels != 2 or source.frames < offset + frames:
                    raise RuntimeError(f"Csound returned an incomplete or incompatible {bus} track")
                source.seek(offset)
                audio = source.read(frames, dtype="float32", always_2d=True)
            if not np.isfinite(audio).all():
                raise RuntimeError(f"Csound returned invalid samples in the {bus} track")
            if bus != "drums" and kicks:
                depth = (0.35 if plan["style"] == "open-format" else 0.61) if bus == "bass" else 0.24
                audio *= _duck(frames, kicks, offset, plan["bpm"], depth)[:, None]
            path = folder / f"{bus}.wav"
            sf.write(path, audio, SAMPLE_RATE, subtype="FLOAT")
            paths[bus] = path
    return paths
