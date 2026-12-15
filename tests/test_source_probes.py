"""Tests locking in the existing behaviour of three ffprobe helpers in helpers/render.py.

is_hdr_source, has_audio_stream and probe_duration each run one ffprobe
command and read its stdout. These tests pin the exact command and keyword
arguments, how each helper reads the output, and the fallback value when
ffprobe fails. ffprobe is never run: the helper module's subprocess "run"
attribute is replaced (via monkeypatch) with a recorder. All values are
synthetic.
"""

import importlib.util
import sys
import types
from pathlib import Path


MODULE_NAME = "video_use_probe_helpers"
MODULE_PATH = Path(__file__).resolve().parents[1] / "helpers" / "render.py"
SPEC = importlib.util.spec_from_file_location(MODULE_NAME, MODULE_PATH)
assert SPEC and SPEC.loader
render = importlib.util.module_from_spec(SPEC)
sys.modules[MODULE_NAME] = render
# Do not write a .pyc under helpers/__pycache__ (outside tmp_path) on load.
_saved_dont_write_bytecode = sys.dont_write_bytecode
sys.dont_write_bytecode = True
try:
    SPEC.loader.exec_module(render)
finally:
    sys.dont_write_bytecode = _saved_dont_write_bytecode


HDR_CMD = [
    "ffprobe", "-v", "error", "-select_streams", "v:0",
    "-show_entries", "stream=color_transfer",
    "-of", "default=noprint_wrappers=1:nokey=1", "clip.mp4",
]
HDR_KWARGS = {"capture_output": True, "text": True, "check": True}

AUDIO_CMD = [
    "ffprobe", "-v", "error", "-select_streams", "a",
    "-show_entries", "stream=index", "-of", "csv=p=0", "clip.mp4",
]
AUDIO_KWARGS = {"check": True, "capture_output": True, "text": True}

DURATION_CMD = [
    "ffprobe", "-v", "error", "-show_entries", "format=duration",
    "-of", "default=nw=1:nk=1", "clip.mp4",
]
DURATION_KWARGS = {"check": True, "capture_output": True, "text": True}


def probe_error():
    """Build the error a failing ffprobe raises, from the helper's own module."""
    err_cls = getattr(render.subprocess, "CalledProcessError")
    return err_cls(1, ["ffprobe"])


def install_fake_run(monkeypatch, stdout="", raises=None):
    """Replace the helper's subprocess run callable with a recorder.

    Every call is appended to the returned list as (cmd, kwargs). The fake
    returns a namespace with the configured stdout, or raises `raises`.
    """
    calls = []

    def fake(cmd, **kwargs):
        calls.append((cmd, kwargs))
        if raises is not None:
            raise raises
        return types.SimpleNamespace(stdout=stdout, stderr="", returncode=0)

    proc_mod = render.subprocess
    monkeypatch.setattr(proc_mod, "run", fake)
    return calls


def test_source_probes_hdr_detects_pq_and_hlg(monkeypatch):
    cases = [
        ("smpte2084\n", True),
        ("arib-std-b67\n", True),
        ("  smpte2084  ", True),
        ("bt709\n", False),
        ("", False),
        ("SMPTE2084", False),
    ]
    for stdout, expected in cases:
        calls = install_fake_run(monkeypatch, stdout=stdout)
        result = render.is_hdr_source(Path("clip.mp4"))
        assert result is expected, stdout
        assert len(calls) == 1
        cmd, kwargs = calls[0]
        assert cmd == HDR_CMD
        assert kwargs == HDR_KWARGS


def test_source_probes_hdr_probe_failure_is_false(monkeypatch):
    calls = install_fake_run(monkeypatch, raises=probe_error())
    assert render.is_hdr_source(Path("clip.mp4")) is False
    assert len(calls) == 1


def test_source_probes_audio_stream_detection(monkeypatch):
    cases = [
        ("0\n", True),
        ("0\n1\n", True),
        ("", False),
        ("\n  \n", False),
    ]
    for stdout, expected in cases:
        calls = install_fake_run(monkeypatch, stdout=stdout)
        result = render.has_audio_stream(Path("clip.mp4"))
        assert result is expected, repr(stdout)
        assert len(calls) == 1
        cmd, kwargs = calls[0]
        assert cmd == AUDIO_CMD
        assert kwargs == AUDIO_KWARGS

    for exc in (probe_error(), FileNotFoundError("ffprobe")):
        calls = install_fake_run(monkeypatch, raises=exc)
        assert render.has_audio_stream(Path("clip.mp4")) is False
        assert len(calls) == 1


def test_source_probes_duration_parses_seconds(monkeypatch):
    cases = [
        ("12.345\n", 12.345),
        ("60", 60.0),
        ("  0.5  ", 0.5),
    ]
    for stdout, expected in cases:
        calls = install_fake_run(monkeypatch, stdout=stdout)
        result = render.probe_duration(Path("clip.mp4"))
        assert isinstance(result, float)
        assert result == expected
        assert len(calls) == 1
        cmd, kwargs = calls[0]
        assert cmd == DURATION_CMD
        assert kwargs == DURATION_KWARGS


def test_source_probes_duration_unusable_output_is_none(monkeypatch):
    for stdout in ("N/A\n", ""):
        calls = install_fake_run(monkeypatch, stdout=stdout)
        assert render.probe_duration(Path("clip.mp4")) is None
        assert len(calls) == 1

    for exc in (probe_error(), FileNotFoundError("ffprobe")):
        calls = install_fake_run(monkeypatch, raises=exc)
        assert render.probe_duration(Path("clip.mp4")) is None
        assert len(calls) == 1
