"""Tests for helpers/timeline_view.py compute_envelope.

ffmpeg never runs: the module's subprocess run is replaced by a fake that
writes a small synthetic mono 16-bit 16 kHz wav to the requested path.
"""

import importlib.util
import types
import wave
from pathlib import Path

import numpy as np
import pytest

MODULE_PATH = Path(__file__).resolve().parent.parent / "helpers" / "timeline_view.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("video_use_envelope", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_wav(path, values):
    data = np.asarray(values, dtype=np.int16).tobytes()
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(data)


@pytest.fixture
def env(monkeypatch, tmp_path):
    module = _load_module()
    # Keep the module's NamedTemporaryFile wav inside tmp_path.
    monkeypatch.setattr(module.tempfile, "tempdir", str(tmp_path))
    sub = module.subprocess
    plan = {"samples": [], "returncode": 0, "write": True}
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        if plan["write"]:
            _write_wav(cmd[-1], plan["samples"])
        return types.SimpleNamespace(returncode=plan["returncode"])

    monkeypatch.setattr(sub, "run", fake_run)
    return types.SimpleNamespace(module=module, sub=sub, plan=plan, calls=calls)


def _envelope(env, samples_list, **kwargs):
    env.plan["samples"] = samples_list
    return env.module.compute_envelope(Path("clip.mp4"), 0.0, 1.0, **kwargs)


def test_envelope_ffmpeg_command(env):
    env.plan["samples"] = [100] * 100
    env.module.compute_envelope(Path("clip.mp4"), 1.5, 4.0, samples=10)

    assert len(env.calls) == 1
    cmd, kwargs = env.calls[0]
    assert cmd[:15] == [
        "ffmpeg", "-y",
        "-ss", "1.500",
        "-i", "clip.mp4",
        "-t", "2.500",
        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
    ]
    assert len(cmd) == 16
    assert cmd[-1].endswith(".wav")
    assert kwargs.get("check") is not True
    assert kwargs["stdout"] is env.sub.DEVNULL
    assert kwargs["stderr"] is env.sub.DEVNULL


def test_envelope_rms_windows_are_normalized_to_one(env):
    result = _envelope(env, [1000] * 500 + [2000] * 500, samples=100)
    assert isinstance(result, np.ndarray)
    assert result.shape == (100,)
    assert list(result[:50]) == pytest.approx([0.5] * 50, abs=1e-4)
    assert list(result[50:]) == pytest.approx([1.0] * 50, abs=1e-4)
    assert float(result.max()) == pytest.approx(1.0, abs=1e-6)

    # Non-constant blocks distinguish RMS from mean-absolute or peak.
    result = _envelope(env, [0, 2000] * 250 + [1000] * 500, samples=100)
    assert result.shape == (100,)
    assert list(result[:50]) == pytest.approx([1.0] * 50, abs=1e-4)
    assert list(result[50:]) == pytest.approx([0.70711] * 50, abs=1e-4)

    result = _envelope(env, [0, -2000] * 250 + [-1000] * 500, samples=100)
    assert result.shape == (100,)
    assert list(result[:50]) == pytest.approx([1.0] * 50, abs=1e-4)
    assert list(result[50:]) == pytest.approx([0.70711] * 50, abs=1e-4)


def test_envelope_truncates_long_audio_and_pads_short_audio(env):
    # (a) 150 samples, window 1: envelope cut to the first 100 values.
    result = _envelope(env, list(range(1, 151)), samples=100)
    assert result.shape == (100,)
    assert float(result[-1]) == pytest.approx(1.0, abs=1e-6)
    assert float(result[0]) == pytest.approx(0.01, abs=1e-6)

    # (b) 50 samples: padded with exact zeros up to 100.
    result = _envelope(env, [500] * 40 + [1000] * 10, samples=100)
    assert result.shape == (100,)
    assert list(result[:40]) == pytest.approx([0.5] * 40, abs=1e-4)
    assert list(result[40:50]) == pytest.approx([1.0] * 10, abs=1e-4)
    assert all(v == 0.0 for v in result[50:])


def test_envelope_silence_stays_all_zero(env):
    result = _envelope(env, [0] * 400, samples=50)
    assert result.shape == (50,)
    assert not np.any(result)


def test_envelope_ffmpeg_failure_or_empty_output_returns_zeros(env):
    # Non-zero return code, even though a wav was written.
    env.plan.update(returncode=1, write=True)
    result = _envelope(env, [1000] * 100, samples=20)
    assert result.shape == (20,)
    assert not np.any(result)

    # Return code 0 but nothing written: the temp file stays empty.
    env.plan.update(returncode=0, write=False)
    result = _envelope(env, [1000] * 100, samples=20)
    assert result.shape == (20,)
    assert not np.any(result)

    # Return code 0 with a wav that has zero frames.
    env.plan.update(returncode=0, write=True)
    result = _envelope(env, [], samples=20)
    assert result.shape == (20,)
    assert not np.any(result)


def test_envelope_temp_wav_is_always_removed(env, monkeypatch):
    env.plan.update(returncode=0, write=True)
    _envelope(env, [1000] * 100, samples=10)
    env.plan.update(returncode=1, write=True)
    _envelope(env, [1000] * 100, samples=10)
    env.plan.update(returncode=0, write=False)
    _envelope(env, [1000] * 100, samples=10)

    assert len(env.calls) == 3
    for cmd, _ in env.calls:
        assert not Path(cmd[-1]).exists()

    seen = []

    def boom(cmd, **kwargs):
        seen.append(cmd)
        raise RuntimeError("ffmpeg exploded")

    monkeypatch.setattr(env.sub, "run", boom)
    with pytest.raises(RuntimeError) as excinfo:
        env.module.compute_envelope(Path("clip.mp4"), 0.0, 1.0, samples=10)
    assert str(excinfo.value) == "ffmpeg exploded"
    assert len(seen) == 1
    assert not Path(seen[0][-1]).exists()


def test_envelope_default_sample_count_is_2000(env):
    result = _envelope(env, [100] * 5000)
    assert result.shape == (2000,)
