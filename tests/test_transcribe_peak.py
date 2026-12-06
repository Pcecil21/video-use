"""helpers/transcribe.py: transcript_path naming and peak_dbfs on 16-bit wavs.

Every test here is hermetic. The module is loaded by file path with a fake
``requests`` installed first, so the real package is not needed and no network
call can happen. The wav files are synthetic, written with the standard library
into tmp_path. Nothing here needs ffmpeg, an API key or a .env file.
"""

import array
import importlib.util
import math
import sys
import types
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest


MODULE_PATH = Path(__file__).parents[1] / "helpers" / "transcribe.py"
FULL_SCALE = 32768


@pytest.fixture
def transcribe_env(tmp_path, monkeypatch):
    """Load transcribe.py against a fake requests module."""
    post_calls = []

    def fake_post(*args, **kwargs):
        post_calls.append((args, kwargs))
        raise AssertionError("network call attempted")

    fake_requests = types.ModuleType("requests")
    fake_requests.post = fake_post
    monkeypatch.setitem(sys.modules, "requests", fake_requests)

    spec = importlib.util.spec_from_file_location(
        "video_use_transcribe_peak", MODULE_PATH
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.requests is fake_requests

    # The real environment key can never leak in.
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)

    return SimpleNamespace(module=module, post_calls=post_calls, tmp_path=tmp_path)


def write_wav(path, samples, framerate=8000):
    """Write a mono 16-bit PCM wav holding exactly these samples."""
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(framerate)
        w.writeframes(array.array("h", samples).tobytes())
    return path


def test_transcribe_peak_path_track_zero_uses_plain_name(transcribe_env):
    module = transcribe_env.module
    tmp_path = transcribe_env.tmp_path
    edit_dir = tmp_path / "edit"
    video = tmp_path / "videos" / "my.clip.mp4"
    expected = edit_dir / "transcripts" / "my.clip.json"

    explicit = module.transcript_path(edit_dir, video, 0)
    default = module.transcript_path(edit_dir, video)

    assert isinstance(explicit, Path)
    assert isinstance(default, Path)
    assert explicit == expected
    assert default == expected
    assert explicit.name == "my.clip.json"

    # Naming only: nothing is created on disk.
    assert not edit_dir.exists()
    assert not expected.exists()
    assert list(tmp_path.iterdir()) == []
    assert transcribe_env.post_calls == []


def test_transcribe_peak_path_nonzero_track_adds_suffix(transcribe_env):
    module = transcribe_env.module
    tmp_path = transcribe_env.tmp_path
    edit_dir = tmp_path / "edit"
    video = tmp_path / "videos" / "my.clip.mp4"
    transcripts = edit_dir / "transcripts"

    track_one = module.transcript_path(edit_dir, video, 1)
    track_two = module.transcript_path(edit_dir, video, 2)
    track_zero = module.transcript_path(edit_dir, video, 0)

    assert track_one == transcripts / "my.clip.track1.json"
    assert track_two == transcripts / "my.clip.track2.json"

    # Track 0 keeps the plain name, never a .track0 suffix.
    assert track_zero == transcripts / "my.clip.json"
    assert track_zero != transcripts / "my.clip.track0.json"
    assert "track0" not in track_zero.name
    assert len({track_zero, track_one, track_two}) == 3

    assert not edit_dir.exists()
    assert transcribe_env.post_calls == []


def test_transcribe_peak_dbfs_silence_is_negative_inf(transcribe_env):
    module = transcribe_env.module
    tmp_path = transcribe_env.tmp_path

    silent = write_wav(tmp_path / "silent.wav", [0] * 64)
    empty = write_wav(tmp_path / "empty.wav", [])

    with wave.open(str(silent), "rb") as w:
        assert w.getnframes() == 64
    with wave.open(str(empty), "rb") as w:
        assert w.getnframes() == 0

    assert module.peak_dbfs(silent) == float("-inf")
    assert module.peak_dbfs(empty) == float("-inf")
    assert transcribe_env.post_calls == []


def test_transcribe_peak_dbfs_known_samples_match_formula(transcribe_env):
    module = transcribe_env.module
    tmp_path = transcribe_env.tmp_path

    half = write_wav(tmp_path / "half.wav", [0, 16384])
    near_full = write_wav(tmp_path / "near_full.wav", [0, 32767, -20, 100])
    full_negative = write_wav(tmp_path / "full_negative.wav", [0, -32768, 10])

    assert math.isclose(
        module.peak_dbfs(half), 20 * math.log10(16384 / FULL_SCALE)
    )
    assert math.isclose(
        module.peak_dbfs(near_full), 20 * math.log10(32767 / FULL_SCALE)
    )
    # The negative full-scale sample has amplitude 32768, which is 0 dBFS.
    assert module.peak_dbfs(full_negative) == 0.0

    assert module.peak_dbfs(half) < 0
    assert module.peak_dbfs(half) < module.peak_dbfs(near_full) < 0

    assert transcribe_env.post_calls == []
