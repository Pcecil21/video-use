"""Tests locking in the existing behaviour of build_final_composite in helpers/render.py.

build_final_composite is the last pass of the render pipeline: base, then
PTS-shifted overlays, then subtitles last. These tests pin the stream-copy
path, the exact ffmpeg inputs, filter_complex text and encoding options, the
printed summary and the error cases. ffmpeg is never run: the helper's own
subprocess module attribute "run" is replaced (via monkeypatch) with a
recorder. Every path lives under pytest's tmp_path; all values are synthetic.
"""

import importlib.util
import sys
import types
from pathlib import Path

import pytest


MODULE_NAME = "video_use_final_composite"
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


COPY_CMD = ["ffmpeg", "-y", "-i", "base.mp4", "-c", "copy", "final.mp4"]

ENCODE_TAIL = [
    "-map", "[outv]",
    "-map", "0:a",
    "-c:v", "libx264", "-preset", "fast", "-crf", "18",
    "-pix_fmt", "yuv420p",
    "-c:a", "copy",
    "-movflags", "+faststart",
    "final.mp4",
]


def install_recorder(monkeypatch):
    """Replace the helper's subprocess run callable with a recorder.

    Every call is appended to the returned list as a tuple (cmd, kwargs).
    """
    calls = []

    def fake(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return types.SimpleNamespace(returncode=0, stdout=None, stderr=b"")

    proc_mod = render.subprocess
    monkeypatch.setattr(proc_mod, "run", fake)
    return calls


def filter_of(cmd):
    return cmd[cmd.index("-filter_complex") + 1]


def test_final_composite_nothing_to_do_copies_base(monkeypatch, tmp_path):
    calls = install_recorder(monkeypatch)
    result = render.build_final_composite(
        Path("base.mp4"), [], None, Path("final.mp4"), tmp_path
    )
    assert result is None
    assert len(calls) == 1
    assert calls[0][0] == COPY_CMD

    calls.clear()
    missing = tmp_path / "missing.srt"
    assert not missing.exists()
    render.build_final_composite(
        Path("base.mp4"), [], missing, Path("final.mp4"), tmp_path
    )
    assert len(calls) == 1
    assert calls[0][0] == COPY_CMD


def test_final_composite_overlay_inputs_and_filters(monkeypatch, tmp_path):
    calls = install_recorder(monkeypatch)
    overlays = [{"file": "ov1.mov", "start_in_output": 2.5, "duration": 4.0}]
    render.build_final_composite(
        Path("base.mp4"), overlays, None, Path("final.mp4"), tmp_path
    )
    assert len(calls) == 1
    cmd = calls[0][0]
    assert cmd[:6] == [
        "ffmpeg", "-y", "-i", "base.mp4", "-i", str((tmp_path / "ov1.mov").resolve()),
    ]
    assert cmd[6] == "-filter_complex"
    assert cmd[7] == (
        "[1:v]setpts=PTS-STARTPTS+2.5/TB[a1];"
        "[0:v][a1]overlay=enable='between(t,2.500,6.500)'[v1];"
        "[v1]null[outv]"
    )
    assert cmd[8:] == ENCODE_TAIL


def test_final_composite_two_overlays_chain_in_order(monkeypatch, tmp_path):
    calls = install_recorder(monkeypatch)
    overlays = [
        {"file": "ov1.mov", "start_in_output": 5.0, "duration": 1.5},
        {"file": "ov2.mov", "start_in_output": 1.0, "duration": 2.0},
    ]
    render.build_final_composite(
        Path("base.mp4"), overlays, None, Path("final.mp4"), tmp_path
    )
    assert len(calls) == 1
    cmd = calls[0][0]
    assert cmd[2:8] == [
        "-i", "base.mp4",
        "-i", str((tmp_path / "ov1.mov").resolve()),
        "-i", str((tmp_path / "ov2.mov").resolve()),
    ]
    assert filter_of(cmd) == (
        "[1:v]setpts=PTS-STARTPTS+5.0/TB[a1];"
        "[2:v]setpts=PTS-STARTPTS+1.0/TB[a2];"
        "[0:v][a1]overlay=enable='between(t,5.000,6.500)'[v1];"
        "[v1][a2]overlay=enable='between(t,1.000,3.000)'[v2];"
        "[v2]null[outv]"
    )


def test_final_composite_subtitles_are_applied_last(monkeypatch, tmp_path):
    srt = tmp_path / "master's.srt"
    srt.write_bytes(b"")
    esc = render.escape_subtitles_path(srt)
    assert "master\\'s.srt" in esc

    calls = install_recorder(monkeypatch)
    overlays = [{"file": "ov1.mov", "start_in_output": 2.5, "duration": 4.0}]
    render.build_final_composite(
        Path("base.mp4"), overlays, srt, Path("final.mp4"), tmp_path
    )
    assert len(calls) == 1
    cmd = calls[0][0]
    fc = filter_of(cmd)
    assert fc == (
        "[1:v]setpts=PTS-STARTPTS+2.5/TB[a1];"
        "[0:v][a1]overlay=enable='between(t,2.500,6.500)'[v1];"
        "[v1]subtitles='" + esc + "':force_style='" + render.SUB_FORCE_STYLE + "'[outv]"
    )
    assert "master's.srt" not in fc
    assert cmd[cmd.index("-map") + 1] == "[outv]"

    calls.clear()
    render.build_final_composite(
        Path("base.mp4"), [], srt, Path("final.mp4"), tmp_path
    )
    assert len(calls) == 1
    cmd = calls[0][0]
    fc = filter_of(cmd)
    assert fc == (
        "[0:v]subtitles='" + esc + "':force_style='" + render.SUB_FORCE_STYLE + "'[outv]"
    )
    assert "master's.srt" not in fc
    assert cmd[2:cmd.index("-filter_complex")] == ["-i", "base.mp4"]
    assert cmd[cmd.index("-map") + 1] == "[outv]"


def test_final_composite_prints_summary(monkeypatch, tmp_path, capsys):
    srt = tmp_path / "summary.srt"
    srt.write_bytes(b"")
    install_recorder(monkeypatch)
    overlays = [
        {"file": "ov1.mov", "start_in_output": 5.0, "duration": 1.5},
        {"file": "ov2.mov", "start_in_output": 1.0, "duration": 2.0},
    ]
    render.build_final_composite(
        Path("base.mp4"), overlays, srt, Path("final.mp4"), tmp_path
    )
    lines = capsys.readouterr().out.splitlines()
    assert any("compositing" in line and "final.mp4" in line for line in lines)
    assert "  overlays: 2, subtitles: yes" in lines


def test_final_composite_units(monkeypatch, tmp_path):
    srt = tmp_path / "unit.srt"
    srt.write_bytes(b"")
    calls = install_recorder(monkeypatch)
    result = render.build_final_composite(
        Path("base.mp4"), [], srt, Path("final.mp4"), tmp_path
    )
    assert result is None
    assert len(calls) == 1
    assert filter_of(calls[0][0]) == (
        "[0:v]subtitles='" + render.escape_subtitles_path(tmp_path / "unit.srt")
        + "':force_style='" + render.SUB_FORCE_STYLE + "'[outv]"
    )


def test_final_composite_invalid(monkeypatch, tmp_path):
    calls = install_recorder(monkeypatch)

    no_duration = [{"file": "ov1.mov", "start_in_output": 1.0}]
    with pytest.raises(KeyError) as excinfo:
        render.build_final_composite(
            Path("base.mp4"), no_duration, None, Path("final.mp4"), tmp_path
        )
    assert excinfo.value.args == ("duration",)
    assert calls == []

    bad_start = [{"file": "ov1.mov", "start_in_output": "soon", "duration": 1.0}]
    with pytest.raises(ValueError):
        render.build_final_composite(
            Path("base.mp4"), bad_start, None, Path("final.mp4"), tmp_path
        )
    assert calls == []

    render.build_final_composite(
        Path("base.mp4"), [], tmp_path / "absent.srt", Path("final.mp4"), tmp_path
    )
    assert len(calls) == 1
    assert calls[0][0] == COPY_CMD
    assert "-filter_complex" not in calls[0][0]


def test_final_composite_cli(monkeypatch, tmp_path, capsys):
    srt = tmp_path / "review's.srt"
    srt.write_bytes(b"")
    esc = render.escape_subtitles_path(srt)
    calls = install_recorder(monkeypatch)

    render.build_final_composite(
        Path("base.mp4"), [], srt, Path("final.mp4"), tmp_path
    )
    assert len(calls) == 1
    assert calls[0][0] == [
        "ffmpeg", "-y", "-i", "base.mp4",
        "-filter_complex",
        "[0:v]subtitles='" + esc + "':force_style='" + render.SUB_FORCE_STYLE + "'[outv]",
        "-map", "[outv]",
        "-map", "0:a",
        "-c:v", "libx264", "-preset", "fast", "-crf", "18",
        "-pix_fmt", "yuv420p",
        "-c:a", "copy",
        "-movflags", "+faststart",
        "final.mp4",
    ]
    lines = capsys.readouterr().out.splitlines()
    assert any("compositing" in line and "final.mp4" in line for line in lines)
    assert "  overlays: 0, subtitles: yes" in lines

    calls.clear()
    overlays = [{"file": "ov1.mov", "start_in_output": 0.5, "duration": 1.25}]
    render.build_final_composite(
        Path("base.mp4"), overlays, srt, Path("final.mp4"), tmp_path
    )
    assert len(calls) == 1
    expected_filter = (
        "[1:v]setpts=PTS-STARTPTS+0.5/TB[a1];"
        "[0:v][a1]overlay=enable='between(t,0.500,1.750)'[v1];"
        "[v1]subtitles='" + esc + "':force_style='" + render.SUB_FORCE_STYLE + "'[outv]"
    )
    assert filter_of(calls[0][0]) == expected_filter
    assert calls[0][0] == [
        "ffmpeg", "-y",
        "-i", "base.mp4",
        "-i", str((tmp_path / "ov1.mov").resolve()),
        "-filter_complex", expected_filter,
    ] + ENCODE_TAIL
    lines = capsys.readouterr().out.splitlines()
    assert "  overlays: 1, subtitles: yes" in lines
