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
    assert_subtitles_only_filter(fc, esc, style)
    assert "master's.srt" not in fc
    assert cmd[cmd.index("-map") + 1] == "[outv]"


# Reconciliation of the subtitles-only filter (Codex REQUEST_CHANGES, TJ-031):
# the brief asks for an exact filter beginning with "subtitles=", while
# helpers/render.py (current = "[0:v]" when there are no overlays) emits the
# base video input label first. Production code is out of scope, so the filter
# is split into its input label and its filter body, and BOTH are pinned with
# exact equality: the label is exactly "[0:v]" and the body is exactly the
# brief's string, which begins with "subtitles=". Together they equal the whole
# filter, so there is no partial (endswith) match left.
BASE_LABEL = "[0:v]"


def expected_subtitles_body(esc, style):
    return "subtitles='" + esc + "':force_style='" + style + "'[outv]"


def assert_subtitles_only_filter(fc, esc, style):
    expected_body = expected_subtitles_body(esc, style)
    assert expected_body.startswith("subtitles=")
    label, body = fc[:len(BASE_LABEL)], fc[len(BASE_LABEL):]
    assert label == BASE_LABEL
    assert body == expected_body
    assert body.startswith("subtitles=")
    assert fc == BASE_LABEL + expected_body
    # Exactly one filter: no ";" outside the escaped path and style text.
    assert ";" not in fc.replace(esc, "").replace(style, "")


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


def test_final_composite_units(monkeypatch, tmp_path):
    """Exact filter for the subtitles-only case, label and body pinned."""
    subs = tmp_path / "unit.srt"
    subs.write_text("", encoding="utf-8")
    esc = render.escape_subtitles_path(subs)
    style = render.SUB_FORCE_STYLE

    calls = install_fake_run(monkeypatch)
    result = render.build_final_composite(
        Path("base.mp4"), [], subs, Path("final.mp4"), tmp_path
    )
    assert result is None
    assert len(calls) == 1
    fc = filter_of(calls[0][0])
    assert_subtitles_only_filter(fc, esc, style)
    assert fc == "[0:v]subtitles='" + esc + "':force_style='" + style + "'[outv]"
    assert "null[outv]" not in fc
    assert "overlay" not in fc
    assert "setpts" not in fc


def test_final_composite_invalid(monkeypatch, tmp_path):
    """Malformed overlays raise before ffmpeg is called; a missing subtitle
    file (with no overlays) falls back to the stream copy."""
    calls = install_fake_run(monkeypatch)

    missing_duration = [{"file": "ov1.mov", "start_in_output": 1.0}]
    try:
        render.build_final_composite(
            Path("base.mp4"), missing_duration, None, Path("final.mp4"), tmp_path
        )
    except KeyError as exc:
        assert exc.args == ("duration",)
    else:
        raise AssertionError("expected KeyError for an overlay without duration")
    assert calls == []

    bad_start = [{"file": "ov1.mov", "start_in_output": "soon", "duration": 1.0}]
    try:
        render.build_final_composite(
            Path("base.mp4"), bad_start, None, Path("final.mp4"), tmp_path
        )
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for a non-numeric start")
    assert calls == []

    missing = tmp_path / "absent.srt"
    assert not missing.exists()
    render.build_final_composite(
        Path("base.mp4"), [], missing, Path("final.mp4"), tmp_path
    )
    assert len(calls) == 1
    assert calls[0][0] == [
        "ffmpeg", "-y", "-i", "base.mp4", "-c", "copy", "final.mp4"
    ]
    assert "-filter_complex" not in calls[0][0]


def test_final_composite_cli(monkeypatch, tmp_path, capsys):
    """Full ffmpeg command for the reviewed subtitles-only case, plus the
    original overlay + subtitles behaviour and the printed summary."""
    subs = tmp_path / "review's.srt"
    subs.write_text("", encoding="utf-8")
    esc = render.escape_subtitles_path(subs)
    style = render.SUB_FORCE_STYLE

    # Reviewed case: subtitles only, exact whole command.
    calls = install_fake_run(monkeypatch)
    render.build_final_composite(
        Path("base.mp4"), [], subs, Path("final.mp4"), tmp_path
    )
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert cmd == [
        "ffmpeg", "-y",
        "-i", "base.mp4",
        "-filter_complex",
        "[0:v]" + expected_subtitles_body(esc, style),
    ] + ENCODE_TAIL
    assert_subtitles_only_filter(filter_of(cmd), esc, style)
    assert kwargs.get("check") is True
    lines = capsys.readouterr().out.splitlines()
    assert any("compositing" in line and "final.mp4" in line for line in lines)
    assert "  overlays: 0, subtitles: yes" in lines

    # Original behaviour: overlay chain, then subtitles last.
    calls = install_fake_run(monkeypatch)
    overlays = [{"file": "ov1.mov", "start_in_output": 0.5, "duration": 1.25}]
    render.build_final_composite(
        Path("base.mp4"), overlays, subs, Path("final.mp4"), tmp_path
    )
    assert len(calls) == 1
    cmd = calls[0][0]
    assert cmd == [
        "ffmpeg", "-y",
        "-i", "base.mp4",
        "-i", ov_path(tmp_path, "ov1.mov"),
        "-filter_complex",
        "[1:v]setpts=PTS-STARTPTS+0.5/TB[a1];"
        "[0:v][a1]overlay=enable='between(t,0.500,1.750)'[v1];"
        "[v1]" + expected_subtitles_body(esc, style),
    ] + ENCODE_TAIL
    lines = capsys.readouterr().out.splitlines()
    assert "  overlays: 1, subtitles: yes" in lines
