"""Build a copyright-free, synthetic Windows scoring pilot. Uses no personal media."""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

import cv2
import numpy as np
import soundfile as sf

RATE = 48000


def music(out, kind):
    tempo = (80, 120, 96)[kind]
    beat = 60 / tempo
    duration = 16 * 4 * beat
    stereo = np.zeros((round(duration * RATE), 2), np.float32)
    rng = np.random.default_rng(123 + kind)

    def lay(start, samples, pan):
        first = round(start * RATE)
        length = min(len(samples), len(stereo) - first)
        if length > 0:
            stereo[first : first + length] += samples[:length, None] * np.array([1 - pan, pan])

    for bar in range(16):
        root = [50, 46, 53, 48][bar % 4] if bar < 14 else 50
        for n, interval in enumerate((0, 3 if root == 50 else 4, 7)):
            freq = 440 * 2 ** ((root + interval + (12 if kind != 1 else 0) - 69) / 12)
            length = 3.9 * beat if kind != 2 else 1.5 * beat
            t = np.arange(round(length * RATE)) / RATE
            env = (1 - np.exp(-t / (0.16 if kind == 0 else 0.025))) * np.exp(-t / (length * 0.65))
            env *= np.clip((length - t) / 0.13, 0, 1)
            note = 0.16 * env * (np.sin(2 * np.pi * freq * t) + 0.14 * np.sin(4 * np.pi * freq * t))
            lay(bar * 4 * beat + (n * 0.1 if kind == 2 else 0), note, (0.32, 0.52, 0.69)[n])
        for k in range(4):
            if kind == 0 and k != 0 or kind == 2 and bar >= 12:
                continue
            t = np.arange(round(0.24 * RATE)) / RATE
            kick = np.sin(2 * np.pi * (45 * t + 3 * (1 - np.exp(-28 * t)))) * np.exp(-22 * t)
            snare = rng.normal(0, 0.3, len(t)) * np.exp(-32 * t)
            drum = kick if k % 2 == 0 else snare
            lay((bar * 4 + k) * beat, (0.65 if kind == 1 else 0.13) * drum, 0.5)
    stereo[-2 * RATE :] *= np.linspace(1, 0, 2 * RATE)[:, None]
    sf.write(out, stereo, RATE, subtype="PCM_16")


def fixture(root):
    root.mkdir(parents=True, exist_ok=False)
    library = root / "library"
    library.mkdir()
    for i, name in enumerate(("017.wav", "034.wav", "052.wav")):
        music(library / name, i)
    speech = root / "speech.wav"
    synth = (
        "Add-Type -AssemblyName System.Speech\n"
        "$v=New-Object System.Speech.Synthesis.SpeechSynthesizer\n"
        "$v.SetOutputToWaveFile([IO.Path]::GetFullPath('speech.wav'))\n"
        "$v.Speak('Hold here. Wait for the light. Now watch what happens.')\n$v.Dispose()"
    )
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", synth], cwd=root, check=True
    )
    raw = root / "picture-silent.mp4"
    writer = cv2.VideoWriter(str(raw), cv2.VideoWriter_fourcc(*"mp4v"), 30000 / 1001, (640, 360))
    if not writer.isOpened():
        raise RuntimeError("Unable to create pilot video")
    for frame in range(720):
        if frame < 180:
            image = np.full((360, 640, 3), (32, 26, 25), np.uint8)
            cv2.circle(image, (150, 182), 26, (120, 165, 215), -1)
            cv2.putText(image, "WAIT", (258, 195), 0, 1.4, (220, 220, 220), 2)
        elif frame < 463:
            image = np.full((360, 640, 3), (55, 43, 18), np.uint8)
            cv2.line(image, (508, 50), (508, 310), (140, 175, 190), 4)
            cv2.circle(image, (60 + round((frame - 180) * 448 / 282), 180), 17, (50, 190, 240), -1)
        else:
            image = np.full((360, 640, 3), (38, 92, 43) if frame < 600 else (25, 27, 26), np.uint8)
            cv2.putText(image, "CLEAR" if frame < 600 else "END", (235, 196), 0, 1.7, (240, 245, 230), 3)
        writer.write(image)
    writer.release()
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(raw),
            "-i",
            str(speech),
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-vf",
            "setpts=N*1001/(30000*TB)",
            "-r",
            "30000/1001",
            "-af",
            "adelay=600:all=1,apad",
            "-t",
            "24.024",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-timecode",
            "01:00:00;00",
            str(root / "reference.mp4"),
        ],
        check=True,
    )
    (root / "markers.json").write_text(
        json.dumps([{"frame": 463, "description": "Gate turns green; land the musical accent."}])
    )
    reference_observation(root)


def reference_observation(root):
    scenes = []
    for start, end, evidence, purpose, search, level in [
        (
            0,
            6.006,
            "A still circle and a voice asking us to wait.",
            "Leave room for the instructions and hold tension.",
            "sparse restrained soft sustained harmony",
            (0.14, 0.34),
        ),
        (
            6.006,
            20.02,
            "A moving circle crosses the gate, then the display turns green.",
            "Build toward the crossing and accent the green signal.",
            "driving punchy drums with a regular pulse",
            (0.38, 0.88),
        ),
        (
            20.02,
            24.024,
            "The screen cuts to the end card.",
            "Resolve and let the last note ring.",
            "gentle resolving chord and decaying piano",
            (0.4, 0.08),
        ),
    ]:
        scenes.append(
            dict(
                start=start,
                end=end,
                observation=evidence,
                purpose=purpose,
                search=search,
                energy_in=level[0],
                energy_out=level[1],
                alternative="",
                music=True,
                protect_speech=start == 0,
                hits=[],
            )
        )
    with (root / "reference.mp4").open("rb") as f:
        sha = hashlib.file_digest(f, "sha256").hexdigest()
    data = {
        "picture_hash": sha,
        "origin": "fixture author's timing notes; no model inference",
        "observation": {"arc": "Anticipation, movement, release.", "scenes": scenes},
    }
    (root / "fixture-observation.json").write_text(json.dumps(data, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    fixture(parser.parse_args().folder.resolve())
