"""Tests locking in the existing behaviour of concat_segments in helpers/render.py.

concat_segments is the lossless concat step of the render pipeline. These tests
pin the _concat.txt list it writes, the exact ffmpeg command and subprocess
kwargs it uses, output-directory creation, list cleanup and the printed line.
ffmpeg is never run: render.subprocess.run is replaced (via monkeypatch) with a
recorder. Every path lives under pytest's tmp_path; all values are synthetic.
"""

import importlib.util
import subprocess
import sys
import types
from pathlib import Path

import pytest


MODULE_NAME = "video_use_concat_segments"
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


def install_fake_run(monkeypatch, render_module, edit_dir):
    """Replace render.subprocess.run with a recorder.

    Returns (calls, list_texts, parent_dir_existed). Each call records
    (cmd, kwargs), the text of edit_dir / "_concat.txt" at call time (the
    function deletes it afterwards) and whether the output's parent directory
    existed at call time.
    """
    calls = []
    list_texts = []
    parent_dir_existed = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        list_texts.append((edit_dir / "_concat.txt").read_text())
        parent_dir_existed.append(Path(cmd[-1]).parent.is_dir())
        return types.SimpleNamespace(returncode=0, stdout=None, stderr=b"")

    monkeypatch.setattr(render_module.subprocess, "run", fake_run)
    return calls, list_texts, parent_dir_existed


def _make_edit_dir(tmp_path):
    edit_dir = tmp_path / "edit"
    edit_dir.mkdir()
    return edit_dir


def _make_segment(tmp_path, name):
    seg = tmp_path / name
    seg.write_bytes(b"")
    return seg


def test_concat_segments_writes_list_with_resolved_paths(monkeypatch, tmp_path):
    edit_dir = _make_edit_dir(tmp_path)
    seg_a = _make_segment(tmp_path, "seg_a.mp4")
    seg_b = _make_segment(tmp_path, "seg_b.mp4")
    calls, list_texts, _ = install_fake_run(monkeypatch, render, edit_dir)

    render.concat_segments([seg_b, seg_a], tmp_path / "out" / "base.mp4", edit_dir)

    assert len(list_texts) == 1
    assert list_texts[0] == (
        "file '" + str(seg_b.resolve()) + "'\n"
        + "file '" + str(seg_a.resolve()) + "'\n"
    )

    # A relative segment path is written as its absolute resolved path.
    seg_c = _make_segment(tmp_path, "seg_c.mp4")
    monkeypatch.chdir(tmp_path)
    relative = Path("seg_c.mp4")
    assert not relative.is_absolute()

    render.concat_segments([relative], tmp_path / "out" / "base.mp4", edit_dir)

    assert len(list_texts) == 2
    expected_abs = str(seg_c.resolve())
    assert Path(expected_abs).is_absolute()
    assert list_texts[1] == "file '" + expected_abs + "'\n"


@pytest.mark.parametrize("out_name", ["base.mp4", "joined_custom.mp4"])
def test_concat_segments_ffmpeg_command_and_kwargs(monkeypatch, tmp_path, out_name):
    edit_dir = _make_edit_dir(tmp_path)
    seg_a = _make_segment(tmp_path, "seg_a.mp4")
    seg_b = _make_segment(tmp_path, "seg_b.mp4")
    calls, _, _ = install_fake_run(monkeypatch, render, edit_dir)
    out_path = tmp_path / "out" / out_name

    render.concat_segments([seg_a, seg_b], out_path, edit_dir)

    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert cmd == [
        "ffmpeg", "-y",
        "-f", "concat", "-safe", "0",
        "-i", str(edit_dir / "_concat.txt"),
        "-c", "copy",
        "-movflags", "+faststart",
        str(out_path),
    ]
    assert kwargs == {
        "check": True,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.PIPE,
    }


def test_concat_segments_creates_output_directory(monkeypatch, tmp_path):
    edit_dir = _make_edit_dir(tmp_path)
    seg_a = _make_segment(tmp_path, "seg_a.mp4")
    _, _, parent_dir_existed = install_fake_run(monkeypatch, render, edit_dir)
    out_dir = tmp_path / "does" / "not" / "exist"
    out_path = out_dir / "base.mp4"
    assert not out_dir.exists()

    render.concat_segments([seg_a], out_path, edit_dir)

    assert out_dir.is_dir()
    assert not out_path.exists()
    assert parent_dir_existed == [True]


@pytest.mark.parametrize("out_name", ["base.mp4", "joined_custom.mp4"])
def test_concat_segments_removes_list_file_and_prints_name(
    monkeypatch, tmp_path, capsys, out_name
):
    edit_dir = _make_edit_dir(tmp_path)
    seg_a = _make_segment(tmp_path, "seg_a.mp4")
    calls, list_texts, _ = install_fake_run(monkeypatch, render, edit_dir)
    out_path = tmp_path / "o" / out_name

    render.concat_segments([seg_a], out_path, edit_dir)

    assert len(calls) == 1
    assert len(list_texts) == 1
    assert not (edit_dir / "_concat.txt").exists()

    out = capsys.readouterr().out
    # The output name must appear as an exact whitespace-separated token, so a
    # different name that merely contains it (e.g. "base.mp4.bak") would fail.
    matching = [
        line
        for line in out.splitlines()
        if "concat" in line and out_name in line.split()
    ]
    assert len(matching) == 1


def test_concat_segments_empty_segment_list(monkeypatch, tmp_path):
    edit_dir = _make_edit_dir(tmp_path)
    # A segment file exists under tmp_path, but the list passed in is empty.
    seg_a = _make_segment(tmp_path, "seg_a.mp4")
    assert seg_a.exists()
    calls, list_texts, parent_dir_existed = install_fake_run(
        monkeypatch, render, edit_dir
    )
    out_path = tmp_path / "empty" / "base.mp4"

    render.concat_segments([], out_path, edit_dir)

    assert out_path.parent.is_dir()
    assert len(calls) == 1
    assert list_texts == [""]
    assert parent_dir_existed == [True]
