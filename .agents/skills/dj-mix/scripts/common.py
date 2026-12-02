"""File, PCM and Windows tool helpers shared by the DJ commands."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np

SAMPLE_RATE = 48000
AUDIO_EXTENSIONS = {".aif", ".aiff", ".flac", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".wma"}


def app_home():
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache") / "dj-mix"


def tool(name, *, required=True):
    configured = os.environ.get(f"DJ_MIX_{name.upper()}")
    if configured:
        found = Path(configured).expanduser()
        if found.is_file():
            return str(found.resolve())
        raise ValueError(f"DJ_MIX_{name.upper()} does not point to an executable: {found}")
    if os.name == "nt":
        paths = {
            "rubberband": ("rubberband-r3.exe", "rubberband.exe"),
            "csound": ("csound.exe", "csound64.exe"),
        }
        for filename in paths.get(name, ()):
            candidates = sorted((app_home() / "tools").glob(f"**/{filename}"))
            if candidates:
                return str(candidates[0])
    found = shutil.which(name)
    if found or not required:
        return found
    raise ValueError(f"{name} is unavailable. Run setup.ps1 or set DJ_MIX_{name.upper()}.")


def _process(args):
    command = [str(part) for part in args]
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True)
    if result.returncode:
        detail = (result.stderr or result.stdout).decode("utf-8", errors="replace").strip()
        raise ValueError(f"{Path(command[0]).name} failed ({result.returncode}): {detail[-1600:]}")
    return result


def run(args):
    return _process(args).stdout.decode("utf-8", errors="replace")


def ffmpeg(args):
    return _process([tool("ffmpeg"), "-nostdin", "-hide_banner", *args])


def audio(path, rate=SAMPLE_RATE, channels=2, start=None, duration=None):
    seek = [] if start is None else ["-ss", f"{start:.9f}"]
    limit = [] if duration is None else ["-t", f"{duration:.9f}"]
    result = ffmpeg(["-v", "error", "-xerror", *seek, "-i", path, "-map", "0:a:0", *limit,
                     "-ar", rate, "-ac", channels, "-f", "f32le", "pipe:1"])
    return np.frombuffer(result.stdout, dtype="<f4").reshape(-1, channels)


def sha256(path):
    with Path(path).open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_text(path, content):
    path = Path(path)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        handle.write(content)
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def write_json(path, value):
    write_text(path, json.dumps(value, allow_nan=False, ensure_ascii=False, indent=2) + "\n")


def sample(seconds):
    return round(seconds * SAMPLE_RATE)


def time_label(seconds):
    minutes, seconds = divmod(round(seconds * 1000), 60000)
    return f"{minutes:02}:{seconds / 1000:06.3f}"
