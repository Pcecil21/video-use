"""Tests locking in the existing behaviour of build_final_composite in helpers/render.py.

build_final_composite is the last pass of the render pipeline: base, then
overlays (PTS-shifted), then subtitles LAST. These tests pin the stream-copy
path, the overlay inputs and filters, the subtitles-last ordering and the
printed summary. ffmpeg is never run: the helper's subprocess module object has
its "run" attribute replaced (via monkeypatch) with a recorder. Every path
lives under pytest's tmp_path; all values are synthetic.
"""

import importlib.util
import sys
import types
from pathlib import Path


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


ENCODE_TAIL = [
    "-map", "[outv]",
    "-map", "0:a",
    "-c:v", "libx264", "-preset", "fast", "-crf", "18",
    "-pix_fmt", "yuv420p",
    "-c:a", "copy",
    "-movflags", "+faststart",
    "final.mp4",
]


def install_fake_run(monkeypatch):
    """Replace the helper's subprocess run callable with a recorder.

    Returns the list `calls`; each call is appended as a tuple (cmd, kwargs).
    """
    calls = []

    def fake(cmd, **kwargs):
        calls.append((list(cmd), kwargs))
        return types.SimpleNamespace(returncode=0, stdout=None, stderr=b"")

    proc_mod = render.subprocess
    monkeypatch.setattr(proc_mod, "run", fake)
    return calls


def filter_of(cmd):
    return cmd[cmd.index("-filter_complex") + 1]


def ov_path(edit_dir, name):
    return str((edit_dir / name).resolve())


def test_final_composite_nothing_to_do_copies_base(monkeypatch, tmp_path):
    expected = ["ffmpeg", "-y", "-i", "base.mp4", "-c", "copy", "final.mp4"]

    calls = install_fake_run(monkeypatch)
    result = render.build_final_composite(
        Path("base.mp4"), [], None, Path("final.mp4"), tmp_path
    )
    assert result is None
    assert len(calls) == 1
    assert calls[0][0] == expected

    missing = tmp_path / "missing.srt"
    assert not missing.exists()
    calls = install_fake_run(monkeypatch)
    render.build_final_composite(
        Path("base.mp4"), [], missing, Path("final.mp4"), tmp_path
    )
    assert len(calls) == 1
    assert calls[0][0] == expected


def test_final_composite_overlay_inputs_and_filters(monkeypatch, tmp_path):
    calls = install_fake_run(monkeypatch)
    overlays = [{"file": "ov1.mov", "start_in_output": 2.5, "duration": 4.0}]
    render.build_final_composite(
        Path("base.mp4"), overlays, None, Path("final.mp4"), tmp_path
    )
    assert len(calls) == 1
    cmd = calls[0][0]
    assert cmd[:6] == [
        "ffmpeg", "-y", "-i", "base.mp4", "-i", ov_path(tmp_path, "ov1.mov")
    ]
    assert cmd[6] == "-filter_complex"
    assert cmd[7] == (
        "[1:v]setpts=PTS-STARTPTS+2.5/TB[a1];"
        "[0:v][a1]overlay=enable='between(t,2.500,6.500)'[v1];"
        "[v1]null[outv]"
    )
    assert cmd[8:] == ENCODE_TAIL


def test_final_composite_two_overlays_chain_in_order(monkeypatch, tmp_path):
    calls = install_fake_run(monkeypatch)
    overlays = [
        {"file": "ov1.mov", "start_in_output": 5.0, "duration": 1.5},
        {"file": "ov2.mov", "start_in_output": 1.0, "duration": 2.0},
    ]
    render.build_final_composite(
        Path("base.mp4"), overlays, None, Path("final.mp4"), tmp_path
    )
    assert len(calls) == 1
    cmd = calls[0][0]
    fc_index = cmd.index("-filter_complex")
    assert cmd[:2] == ["ffmpeg", "-y"]
    assert cmd[2:fc_index] == [
        "-i", "base.mp4",
        "-i", ov_path(tmp_path, "ov1.mov"),
        "-i", ov_path(tmp_path, "ov2.mov"),
    ]
    assert filter_of(cmd) == (
        "[1:v]setpts=PTS-STARTPTS+5.0/TB[a1];"
        "[2:v]setpts=PTS-STARTPTS+1.0/TB[a2];"
        "[0:v][a1]overlay=enable='between(t,5.000,6.500)'[v1];"
        "[v1][a2]overlay=enable='between(t,1.000,3.000)'[v2];"
        "[v2]null[outv]"
    )
    assert cmd[fc_index + 2:] == ENCODE_TAIL


def test_final_composite_subtitles_are_applied_last(monkeypatch, tmp_path):
    subs = tmp_path / "master's.srt"
    subs.write_text("", encoding="utf-8")
    esc = render.escape_subtitles_path(subs)
    # Containment check, independent of the parent directory's name.
    assert "master\\'s.srt" in esc
    style = render.SUB_FORCE_STYLE

    # With one overlay: subtitles follow the overlay chain, no null filter.
    calls = install_fake_run(monkeypatch)
    overlays = [{"file": "ov1.mov", "start_in_output": 2.5, "duration": 4.0}]
    render.build_final_composite(
        Path("base.mp4"), overlays, subs, Path("final.mp4"), tmp_path
    )
    assert len(calls) == 1
    cmd = calls[0][0]
    fc = filter_of(cmd)
    assert fc == (
        "[1:v]setpts=PTS-STARTPTS+2.5/TB[a1];"
        "[0:v][a1]overlay=enable='between(t,2.500,6.500)'[v1];"
        "[v1]subtitles='" + esc + "':force_style='" + style + "'[outv]"
    )
    assert fc.split(";")[-1].startswith("[v1]subtitles=")
    assert "null[outv]" not in fc
    assert "master's.srt" not in fc
    assert cmd[cmd.index("-map") + 1] == "[outv]"

    # Without overlays: the subtitles filter is the only filter.
    calls = install_fake_run(monkeypatch)
    render.build_final_composite(
        Path("base.mp4"), [], subs, Path("final.mp4"), tmp_path
    )
    assert len(calls) == 1
    cmd = calls[0][0]
    fc_index = cmd.index("-filter_complex")
    assert cmd[2:fc_index] == ["-i", "base.mp4"]
    fc = cmd[fc_index + 1]
    # The brief's filter for this case is the subtitles filter below. The real
    # code (helpers/render.py, current = "[0:v]" when there are no overlays)
    # prefixes it with the base video label, so pin both: the brief's text
    # and the exact "[0:v]" input label the existing code emits.
    expected_subs = "subtitles='" + esc + "':force_style='" + style + "'[outv]"
    assert fc.endswith(expected_subs)
    assert fc == "[0:v]" + expected_subs
    assert ";" not in fc.replace(esc, "").replace(style, "")
    assert "master's.srt" not in fc
    assert cmd[cmd.index("-map") + 1] == "[outv]"


def test_final_composite_prints_summary(monkeypatch, tmp_path, capsys):
    subs = tmp_path / "master.srt"
    subs.write_text("", encoding="utf-8")
    calls = install_fake_run(monkeypatch)
    overlays = [
        {"file": "ov1.mov", "start_in_output": 5.0, "duration": 1.5},
        {"file": "ov2.mov", "start_in_output": 1.0, "duration": 2.0},
    ]
    render.build_final_composite(
        Path("base.mp4"), overlays, subs, Path("final.mp4"), tmp_path
    )
    assert len(calls) == 1
    lines = capsys.readouterr().out.splitlines()
    assert any("compositing" in line and "final.mp4" in line for line in lines)
    assert "  overlays: 2, subtitles: yes" in lines
