"""helpers/transcribe.py: count_audio_tracks and extract_audio commands.

Every test here is hermetic. The module is loaded by file path; a fake
``requests`` is installed first only when the real package is missing, and no
test calls requests, so no network call can happen. The helper's own
subprocess ``run`` callable is replaced through monkeypatch with a recorder, so
ffprobe and ffmpeg are never run. All paths are invented relative names.
"""

import importlib.util
import sys
import types
from pathlib import Path

import pytest


MODULE_PATH = Path(__file__).parents[1] / "helpers" / "transcribe.py"

FFPROBE_PREFIX = [
    "ffprobe", "-v", "error", "-select_streams", "a",
    "-show_entries", "stream=index", "-of", "csv=p=0",
]
FFPROBE_KWARGS = {"capture_output": True, "text": True}


@pytest.fixture
def transcribe(monkeypatch):
    """Load transcribe.py, with a fake requests module only if none is installed.

    An installed ``requests`` is left in place; no test here calls it.
    """
    fake_requests = None
    try:
        importlib.import_module("requests")
    except ImportError:

        def fake_post(*args, **kwargs):
            raise AssertionError("network call attempted")

        fake_requests = types.ModuleType("requests")
        fake_requests.post = fake_post
        monkeypatch.setitem(sys.modules, "requests", fake_requests)

    spec = importlib.util.spec_from_file_location(
        "video_use_audio_tracks", MODULE_PATH
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if fake_requests is not None:
        assert module.requests is fake_requests
    return module


def install_recorder(monkeypatch, transcribe, stdout=""):
    """Replace the helper's subprocess run callable with a recorder.

    Returns the list ``calls``; each call is appended as (cmd, kwargs).
    """
    calls = []

    def fake(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return types.SimpleNamespace(stdout=stdout, stderr="", returncode=0)

    proc_mod = transcribe.subprocess
    monkeypatch.setattr(proc_mod, "run", fake)
    return calls


def expected_kwargs(transcribe):
    return {
        "check": True,
        "stdout": transcribe.subprocess.DEVNULL,
        "stderr": transcribe.subprocess.DEVNULL,
    }


def ffmpeg_cmd(src, dest, track=0):
    return [
        "ffmpeg", "-y", "-i", src,
        "-map", f"0:a:{track}",
        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
        dest,
    ]


def test_audio_tracks_count_uses_ffprobe_command(monkeypatch, transcribe):
    calls = install_recorder(monkeypatch, transcribe, stdout="0\n1\n")
    assert transcribe.count_audio_tracks(Path("clip.mp4")) == 2
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert cmd == [
        "ffprobe", "-v", "error", "-select_streams", "a",
        "-show_entries", "stream=index", "-of", "csv=p=0", "clip.mp4",
    ]
    assert kwargs == {"capture_output": True, "text": True}

    calls = install_recorder(monkeypatch, transcribe, stdout="0\n")
    nested = Path("inputs") / "clip.mp4"
    assert transcribe.count_audio_tracks(nested) == 1
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert cmd[-1] == str(nested)
    assert cmd == FFPROBE_PREFIX + [str(nested)]
    assert kwargs == FFPROBE_KWARGS


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        ("", 0),
        ("\n\n   \n", 0),
        ("0\n", 1),
        ("0\n1\n2\n", 3),
        ("  0  \n\n  1\n", 2),
        ("0\n   \n1\n", 2),
        ("0\n1", 2),
        ("1\n3\n", 2),
        ("2\n", 1),
    ],
)
def test_audio_tracks_count_ignores_blank_lines_and_whitespace(
    monkeypatch, transcribe, stdout, expected
):
    calls = install_recorder(monkeypatch, transcribe, stdout=stdout)
    assert transcribe.count_audio_tracks(Path("clip.mp4")) == expected
    assert len(calls) == 1


def test_audio_tracks_extract_default_track_command(monkeypatch, transcribe):
    EXPECTED_KWARGS = expected_kwargs(transcribe)

    calls = install_recorder(monkeypatch, transcribe)
    transcribe.extract_audio(Path("clip.mp4"), Path("out.wav"))
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert cmd == [
        "ffmpeg", "-y", "-i", "clip.mp4", "-map", "0:a:0", "-vn",
        "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "out.wav",
    ]
    assert kwargs == EXPECTED_KWARGS

    calls = install_recorder(monkeypatch, transcribe)
    src = Path("inputs") / "clip.mp4"
    dest = Path("outputs") / "out.wav"
    transcribe.extract_audio(src, dest)
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert cmd == ffmpeg_cmd(str(src), str(dest))
    assert cmd[cmd.index("-i") + 1] == str(src)
    assert cmd[-1] == str(dest)
    assert kwargs == EXPECTED_KWARGS


def test_audio_tracks_extract_selected_track_maps_index(monkeypatch, transcribe):
    EXPECTED_KWARGS = expected_kwargs(transcribe)

    for track in (2, 1):
        calls = install_recorder(monkeypatch, transcribe)
        transcribe.extract_audio(Path("clip.mp4"), Path("out.wav"), audio_track=track)
        assert len(calls) == 1
        cmd, kwargs = calls[0]
        i = cmd.index("-map")
        assert cmd[i + 1] == f"0:a:{track}"
        assert cmd == ffmpeg_cmd("clip.mp4", "out.wav", track)
        assert kwargs == EXPECTED_KWARGS


def test_audio_tracks_extract_returns_none(monkeypatch, transcribe):
    calls = install_recorder(monkeypatch, transcribe)
    assert transcribe.extract_audio(Path("clip.mp4"), Path("out.wav")) is None
    assert len(calls) == 1
