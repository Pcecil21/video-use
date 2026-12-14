"""Tests for helpers/grade.py apply_grade (synthetic only; ffmpeg is never run)."""

from __future__ import annotations

import importlib.util
import types
from pathlib import Path

import pytest

GRADE_PATH = Path(__file__).resolve().parent.parent / "helpers" / "grade.py"


def _load_grade():
    spec = importlib.util.spec_from_file_location("video_use_apply_grade", GRADE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


grade = _load_grade()


def _install_recorder(monkeypatch):
    calls = []
    parent_dir_existed = []

    def fake(cmd, **kwargs):
        calls.append((cmd, kwargs))
        parent_dir_existed.append(Path(cmd[-1]).parent.is_dir())
        return types.SimpleNamespace(returncode=0)

    proc_mod = grade.subprocess
    monkeypatch.setattr(proc_mod, "run", fake)
    return calls, parent_dir_existed


def _reencode_cmd(filter_string, out):
    return [
        "ffmpeg", "-y", "-i", "in.mp4",
        "-vf", filter_string,
        "-c:v", "libx264", "-preset", "fast", "-crf", "18",
        "-pix_fmt", "yuv420p",
        "-c:a", "copy",
        "-movflags", "+faststart",
        str(out),
    ]


def test_apply_grade_empty_filter_stream_copies(monkeypatch, tmp_path):
    calls, _ = _install_recorder(monkeypatch)
    out = tmp_path / "out" / "graded.mp4"

    grade.apply_grade(Path("in.mp4"), out, "")

    assert len(calls) == 1
    cmd, _kwargs = calls[0]
    assert cmd == ["ffmpeg", "-y", "-i", "in.mp4", "-c", "copy", str(out)]


def test_apply_grade_filter_reencodes_with_vf(monkeypatch, tmp_path):
    calls, _ = _install_recorder(monkeypatch)
    out = tmp_path / "out" / "graded.mp4"

    grade.apply_grade(Path("in.mp4"), out, "eq=contrast=1.1")

    assert len(calls) == 1
    first_cmd, _kwargs = calls[0]
    assert first_cmd == _reencode_cmd("eq=contrast=1.1", out)

    grade.apply_grade(Path("in.mp4"), out, "curves=preset=vintage")

    assert len(calls) == 2
    second_cmd, _kwargs = calls[1]
    vf_index = second_cmd.index("-vf")
    assert second_cmd[vf_index + 1] == "curves=preset=vintage"
    assert second_cmd == _reencode_cmd("curves=preset=vintage", out)
    # Nothing but the filter element changed between the two commands.
    diffs = [i for i, (a, b) in enumerate(zip(first_cmd, second_cmd)) if a != b]
    assert len(first_cmd) == len(second_cmd)
    assert diffs == [vf_index + 1]


@pytest.mark.parametrize("filter_string", ["", "eq=contrast=1.1"])
def test_apply_grade_creates_output_directory_before_command(
    monkeypatch, tmp_path, filter_string
):
    calls, parent_dir_existed = _install_recorder(monkeypatch)
    out = tmp_path / "a" / "b" / "graded.mp4"
    assert not (tmp_path / "a").exists()

    grade.apply_grade(Path("in.mp4"), out, filter_string)

    assert (tmp_path / "a" / "b").is_dir()
    assert len(calls) == 1
    assert parent_dir_existed == [True]


@pytest.mark.parametrize("filter_string", ["", "eq=contrast=1.1"])
def test_apply_grade_returns_none(monkeypatch, tmp_path, filter_string):
    _install_recorder(monkeypatch)
    out = tmp_path / "out" / "graded.mp4"

    result = grade.apply_grade(Path("in.mp4"), out, filter_string)

    assert result is None
