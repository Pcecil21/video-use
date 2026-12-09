"""Tests for the pure and argument-handling parts of helpers/timeline_view.py.

Covers words_in_range, find_silences, extract_frames (with subprocess.run
faked so ffmpeg never runs) and main() argument handling (with
render_timeline replaced). All data is synthetic.
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

_HELPER_PATH = Path(__file__).resolve().parent.parent / "helpers" / "timeline_view.py"
_SPEC = importlib.util.spec_from_file_location("video_use_timeline_view_helpers", _HELPER_PATH)
timeline_view = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(timeline_view)


def _write_json(path, data):
    path.write_text(json.dumps(data), encoding="ascii")
    return path


def _install_fake_run(monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((list(cmd), kwargs))
        return None

    monkeypatch.setattr(timeline_view.subprocess, "run", fake_run)
    return calls


def _value_after(cmd, flag):
    return cmd[cmd.index(flag) + 1]


# -------- words_in_range -----------------------------------------------------


def test_timeline_view_words_in_range_filters_by_overlap(tmp_path):
    words = [
        {"text": "before", "type": "word", "start": 0.0, "end": 1.0},
        {"text": "edge_in", "type": "word", "start": 0.5, "end": 1.2},
        {"text": "mid", "type": "word", "start": 2.0, "end": 2.5},
        {"text": " ", "type": "spacing", "start": 2.5, "end": 2.75},
        {"text": "nostart", "type": "word", "end": 3.0},
        {"text": "noend", "type": "word", "start": 3.0},
        {"text": "edge_out", "start": 4.5, "end": 6.0},
        {"text": "after", "type": "word", "start": 5.0, "end": 5.5},
    ]
    path = _write_json(tmp_path / "t.json", {"words": words})

    result = timeline_view.words_in_range(path, 1.0, 5.0)

    assert [w["text"] for w in result] == ["edge_in", "mid", " ", "edge_out"]
    assert result == [words[1], words[2], words[3], words[6]]
    assert "type" not in result[3]


def test_timeline_view_words_in_range_missing_or_empty_transcript(tmp_path):
    assert timeline_view.words_in_range(tmp_path / "missing.json", 1.0, 5.0) == []

    empty_obj = _write_json(tmp_path / "empty_obj.json", {})
    assert timeline_view.words_in_range(empty_obj, 1.0, 5.0) == []

    empty_list = _write_json(tmp_path / "empty_list.json", {"words": []})
    assert timeline_view.words_in_range(empty_list, 1.0, 5.0) == []


# -------- find_silences ------------------------------------------------------


def test_timeline_view_find_silences_between_tokens_and_edges():
    words = [
        {"text": "w1", "type": "word", "start": 0.0, "end": 1.0},
        {"text": " ", "type": "spacing", "start": 1.0, "end": 1.5},
        {"text": "w2", "type": "word", "start": 1.5, "end": 2.0},
        {"text": "w3", "type": "word", "start": 2.25, "end": 3.0},
    ]
    assert timeline_view.find_silences(words, 0.0, 10.0) == [(1.0, 1.5), (3.0, 10.0)]
    assert timeline_view.find_silences(words, 0.0, 10.0, threshold=1.0) == [(3.0, 10.0)]

    leading = [{"text": "one", "type": "word", "start": 2.0, "end": 3.0}]
    assert timeline_view.find_silences(leading, 1.0, 3.0) == [(1.0, 2.0)]

    clamped = [
        {"text": "early", "type": "word", "start": 0.5, "end": 1.5},
        {"text": "late", "type": "word", "start": 2.0, "end": 3.0},
    ]
    assert timeline_view.find_silences(clamped, 1.0, 3.0) == [(1.5, 2.0)]


def test_timeline_view_find_silences_without_words_and_custom_threshold():
    assert timeline_view.find_silences([], 0.0, 2.0) == [(0.0, 2.0)]
    assert timeline_view.find_silences([], 0.0, 0.25) == []
    assert timeline_view.find_silences([], 0.0, 0.25, threshold=0.25) == [(0.0, 0.25)]


# -------- extract_frames -----------------------------------------------------


def test_timeline_view_extract_frames_times_and_ffmpeg_arguments(tmp_path, monkeypatch):
    calls = _install_fake_run(monkeypatch)
    video = Path("clip.mp4")
    dest = tmp_path / "a" / "b"

    result = timeline_view.extract_frames(video, 1.0, 5.0, 3, dest)

    assert result == [dest / "f_000.jpg", dest / "f_001.jpg", dest / "f_002.jpg"]
    assert dest.is_dir()
    assert len(calls) == 3
    assert [_value_after(cmd, "-ss") for cmd, _ in calls] == ["1.000", "3.000", "5.000"]

    first_cmd, first_kwargs = calls[0]
    assert first_cmd[0] == "ffmpeg"
    assert _value_after(first_cmd, "-i") == str(Path("clip.mp4"))
    assert _value_after(first_cmd, "-frames:v") == "1"
    assert _value_after(first_cmd, "-vf") == "scale=320:-2"
    assert first_cmd[-1] == str(dest / "f_000.jpg")
    assert first_kwargs.get("check") is True

    # n == 1 -> the midpoint.
    calls.clear()
    folder = tmp_path / "one"
    result = timeline_view.extract_frames(video, 1.0, 5.0, 1, folder)
    assert len(calls) == 1
    assert _value_after(calls[0][0], "-ss") == "3.000"
    assert result == [folder / "f_000.jpg"]

    # n below 1 is treated as 1.
    calls.clear()
    timeline_view.extract_frames(video, 1.0, 5.0, 0, tmp_path / "zero")
    assert len(calls) == 1
    assert _value_after(calls[0][0], "-ss") == "3.000"

    # n == 2 -> both ends.
    calls.clear()
    timeline_view.extract_frames(video, 1.0, 5.0, 2, tmp_path / "two")
    assert [_value_after(cmd, "-ss") for cmd, _ in calls] == ["1.000", "5.000"]


# -------- main ---------------------------------------------------------------


def test_timeline_view_main_rejects_bad_arguments(tmp_path, monkeypatch, capsys):
    def no_render(*args, **kwargs):
        raise AssertionError("render_timeline must not be called")

    monkeypatch.setattr(timeline_view, "render_timeline", no_render)

    # (1) --edl is not implemented.
    monkeypatch.setattr(sys, "argv", ["timeline_view.py", "--edl", str(tmp_path / "e.json")])
    with pytest.raises(SystemExit) as exc:
        timeline_view.main()
    assert exc.value.code == "--edl mode is not implemented yet; use range mode"

    # (2) and (3) missing positional arguments.
    video = tmp_path / "any.mp4"
    for argv in (["timeline_view.py"], ["timeline_view.py", str(video), "1"]):
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit) as exc:
            timeline_view.main()
        assert exc.value.code == 2
        assert "video, start, and end are required" in capsys.readouterr().err

    # (4) missing video file.
    missing = tmp_path / "missing.mp4"
    monkeypatch.setattr(sys, "argv", ["timeline_view.py", str(missing), "1", "2"])
    with pytest.raises(SystemExit) as exc:
        timeline_view.main()
    assert exc.value.code == "video not found: " + str(missing.resolve())

    # (5) end not after start.
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"")
    for start, end in (("5", "5"), ("5", "4")):
        monkeypatch.setattr(sys, "argv", ["timeline_view.py", str(clip), start, end])
        with pytest.raises(SystemExit) as exc:
            timeline_view.main()
        assert exc.value.code == "end must be > start"


def test_timeline_view_main_default_paths_and_options(tmp_path, monkeypatch):
    folder = tmp_path / "project"
    folder.mkdir()
    video = folder / "clip.mp4"
    video.write_bytes(b"")

    recorded = []

    def fake_render(**kwargs):
        recorded.append(kwargs)

    monkeypatch.setattr(timeline_view, "render_timeline", fake_render)

    # (1) Defaults: no transcript, default output path, 10 frames.
    monkeypatch.setattr(sys, "argv", ["timeline_view.py", str(video), "1", "3.5"])
    timeline_view.main()
    assert len(recorded) == 1
    call = recorded[0]
    resolved = video.resolve()
    verify_dir = resolved.parent / "edit" / "verify"
    assert call["video"] == resolved
    assert call["start"] == 1.0 and isinstance(call["start"], float)
    assert call["end"] == 3.5 and isinstance(call["end"], float)
    assert call["n_frames"] == 10 and type(call["n_frames"]) is int
    assert call["transcript"] is None
    assert call["out_path"] == verify_dir / "clip_1.00-3.50.png"
    assert verify_dir.is_dir()

    # (2) Transcript auto-resolve.
    transcripts = resolved.parent / "edit" / "transcripts"
    transcripts.mkdir(parents=True)
    auto = transcripts / "clip.json"
    auto.write_text("{}", encoding="ascii")
    recorded.clear()
    timeline_view.main()
    assert len(recorded) == 1
    assert recorded[0]["transcript"] == auto

    # (3) Explicit transcript, output and frame count are passed through.
    out_png = tmp_path / "o.png"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "timeline_view.py",
            str(video), "1", "3.5",
            "--transcript", "other.json",
            "-o", str(out_png),
            "--n-frames", "4",
        ],
    )
    recorded.clear()
    timeline_view.main()
    assert len(recorded) == 1
    call = recorded[0]
    assert call["transcript"] == Path("other.json")
    assert call["out_path"] == Path(str(out_png))
    assert call["n_frames"] == 4 and type(call["n_frames"]) is int
