"""Tests for render.main(): the orchestration around the render pipeline.

Every pipeline step is replaced by a recorder, so ffmpeg never runs. All
values are synthetic and every file lives under pytest's tmp_path.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

RENDER_PATH = Path(__file__).resolve().parent.parent / "helpers" / "render.py"
MB = 1048576


def _load_render():
    spec = importlib.util.spec_from_file_location("video_use_render_main", RENDER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def rig(monkeypatch):
    render = _load_render()
    state = {"render": render, "calls": [], "mix_result": True, "composite_bytes": MB}
    calls = state["calls"]

    def extract(edl, edit_dir, **kwargs):
        calls.append(("extract", edl, edit_dir, kwargs))
        return [edit_dir / "seg_00.mp4", edit_dir / "seg_01.mp4"]

    def concat(segment_paths, out_path, edit_dir):
        calls.append(("concat", list(segment_paths), out_path, edit_dir))

    def mix(video_path, music_cfg, out_path, edit_dir):
        calls.append(("mix", video_path, music_cfg, out_path, edit_dir, out_path.exists()))
        return state["mix_result"]

    def srt(edl, edit_dir, out_path):
        calls.append(("srt", edl, edit_dir, out_path))

    def composite(base_path, overlays, subtitles_path, out_path, edit_dir):
        calls.append(("composite", base_path, overlays, subtitles_path, out_path, edit_dir))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"\0" * state["composite_bytes"])

    def loudnorm(input_path, output_path, preview=False):
        calls.append(("loudnorm", input_path, output_path, preview, input_path.exists()))
        output_path.write_bytes(b"\0" * 2097152)
        return True

    monkeypatch.setattr(render, "extract_all_segments", extract)
    monkeypatch.setattr(render, "concat_segments", concat)
    monkeypatch.setattr(render, "mix_music_bed", mix)
    monkeypatch.setattr(render, "build_master_srt", srt)
    monkeypatch.setattr(render, "build_final_composite", composite)
    monkeypatch.setattr(render, "apply_loudnorm_two_pass", loudnorm)
    return state


def _paths(tmp_path):
    return (tmp_path / "proj").resolve(), (tmp_path / "out" / "final.mp4").resolve()


def _names(rig):
    return [c[0] for c in rig["calls"]]


def _calls(rig, name):
    return [c for c in rig["calls"] if c[0] == name]


def _check_done(capsys, out_path, size_text):
    text = capsys.readouterr().out
    lines = text.splitlines()
    assert lines[-1] == f"done: {out_path} ({size_text} MB)"
    assert lines[-2] == ""
    assert sum(1 for line in lines if line.startswith("done: ")) == 1
    return text


def _run(rig, monkeypatch, tmp_path, capsys, edl, *flags, edl_arg=None, out_arg=None):
    proj = tmp_path / "proj"
    proj.mkdir(parents=True, exist_ok=True)
    (proj / "edl.json").write_text(json.dumps(edl))
    rig["calls"].clear()
    edl_text = edl_arg if edl_arg is not None else str(proj / "edl.json")
    out_text = out_arg if out_arg is not None else str(tmp_path / "out" / "final.mp4")
    monkeypatch.setattr(sys, "argv", ["render.py", edl_text, "-o", out_text, *flags])
    rig["render"].main()
    size = rig["composite_bytes"] if "--no-loudnorm" in flags else 2097152
    return _check_done(capsys, _paths(tmp_path)[1], f"{size / MB:.1f}")


def test_render_main_edl_not_found(rig, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "proj").mkdir()
    monkeypatch.setattr(
        sys, "argv", ["render.py", "proj/missing.json", "-o", "out/final.mp4"]
    )
    with pytest.raises(SystemExit) as excinfo:
        rig["render"].main()
    expected = (tmp_path / "proj" / "missing.json").resolve()
    assert excinfo.value.code == f"edl not found: {expected}"
    assert rig["calls"] == []


def test_render_main_default_pipeline(rig, monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    edl = {"ranges": [{"source": "a"}]}
    text = _run(
        rig, monkeypatch, tmp_path, capsys, edl,
        edl_arg="proj/edl.json", out_arg="out/final.mp4",
    )
    edit_dir, out_path = _paths(tmp_path)
    prenorm = out_path.with_suffix(".prenorm.mp4")
    assert _names(rig) == ["extract", "concat", "composite", "loudnorm"]
    extract, concat, composite, loudnorm = rig["calls"]
    assert extract == (
        "extract", edl, edit_dir, {"preview": False, "draft": False, "fps": None}
    )
    assert concat == (
        "concat",
        [edit_dir / "seg_00.mp4", edit_dir / "seg_01.mp4"],
        edit_dir / "base.mp4",
        edit_dir,
    )
    assert composite == ("composite", edit_dir / "base.mp4", [], None, prenorm, edit_dir)
    assert loudnorm == ("loudnorm", prenorm, out_path, False, True)
    assert not prenorm.exists()
    assert any("loudness normalization" in line for line in text.splitlines())
    assert text.splitlines()[-1] == f"done: {out_path} (2.0 MB)"


def test_render_main_modes_pick_base_names_and_flags(rig, monkeypatch, tmp_path, capsys):
    edit_dir, out_path = _paths(tmp_path)
    cases = [
        (["--draft"], False, True, "base_draft.mp4", True),
        (["--preview"], True, False, "base_preview.mp4", False),
        (["--draft", "--preview"], True, True, "base_draft.mp4", True),
    ]
    for flags, preview, draft, base_name, norm_preview in cases:
        _run(rig, monkeypatch, tmp_path, capsys, {"ranges": []}, *flags)
        assert _names(rig) == ["extract", "concat", "composite", "loudnorm"]
        extract, concat, composite, loudnorm = rig["calls"]
        assert extract[3] == {"preview": preview, "draft": draft, "fps": None}
        assert concat[2] == edit_dir / base_name
        assert composite[1] == edit_dir / base_name
        assert loudnorm[3] is norm_preview
        assert loudnorm[2] == out_path


def test_render_main_no_loudnorm_and_fps(rig, monkeypatch, tmp_path, capsys):
    edit_dir, out_path = _paths(tmp_path)
    rig["composite_bytes"] = 1572864
    text = _run(
        rig, monkeypatch, tmp_path, capsys, {"ranges": []},
        "--no-loudnorm", "--fps", "30",
    )
    assert _names(rig) == ["extract", "concat", "composite"]
    assert rig["calls"][0][3]["fps"] == "30/1"
    assert rig["calls"][2][4] == out_path
    assert "loudness normalization" not in text
    lines = text.splitlines()
    assert lines[-1] == f"done: {out_path} (1.5 MB)"
    assert lines[-2] == ""

    for given, expected in [
        ("29.97", "2997/100"),
        ("30000/1001", "30000/1001"),
        ("60000/2002", "30000/1001"),
    ]:
        _run(
            rig, monkeypatch, tmp_path, capsys, {"ranges": []},
            "--no-loudnorm", "--fps", given,
        )
        assert rig["calls"][0][3]["fps"] == expected


def test_render_main_music_bed(rig, monkeypatch, tmp_path, capsys):
    edit_dir, out_path = _paths(tmp_path)
    music = {"file": "bed.mp3"}
    edl = {"music": music}
    base = edit_dir / "base.mp4"
    mixed = edit_dir / "base_music.mp4"

    # (a) stale mix output is removed before mixing; mix result becomes the base
    edit_dir.mkdir(parents=True, exist_ok=True)
    mixed.write_bytes(b"stale")
    _run(rig, monkeypatch, tmp_path, capsys, edl, "--no-loudnorm")
    assert _names(rig) == ["extract", "concat", "mix", "composite"]
    mix = _calls(rig, "mix")[0]
    assert mix[1:5] == (base, music, mixed, edit_dir)
    assert mix[5] is False
    assert _calls(rig, "composite")[0][1] == mixed

    # (b) mix returns False: the plain base is kept
    rig["mix_result"] = False
    _run(rig, monkeypatch, tmp_path, capsys, edl, "--no-loudnorm")
    assert _names(rig) == ["extract", "concat", "mix", "composite"]
    assert _calls(rig, "mix")[0][1:5] == (base, music, mixed, edit_dir)
    assert _calls(rig, "composite")[0][1] == base

    # (c) music with default loudness normalization
    rig["mix_result"] = True
    _run(rig, monkeypatch, tmp_path, capsys, edl)
    prenorm = out_path.with_suffix(".prenorm.mp4")
    assert _names(rig) == ["extract", "concat", "mix", "composite", "loudnorm"]
    composite = _calls(rig, "composite")[0]
    assert composite[1] == mixed
    assert composite[4] == prenorm
    assert _calls(rig, "loudnorm")[0][1] == prenorm

    # (e) draft render mixes into base_draft_music.mp4
    _run(rig, monkeypatch, tmp_path, capsys, edl, "--draft", "--no-loudnorm")
    assert _names(rig) == ["extract", "concat", "mix", "composite"]
    mix = _calls(rig, "mix")[0]
    assert mix[1] == edit_dir / "base_draft.mp4"
    assert mix[3] == edit_dir / "base_draft_music.mp4"
    assert _calls(rig, "composite")[0][1] == edit_dir / "base_draft_music.mp4"

    # (d) --no-music skips the mix step
    _run(rig, monkeypatch, tmp_path, capsys, edl, "--no-loudnorm", "--no-music")
    assert _names(rig) == ["extract", "concat", "composite"]
    assert _calls(rig, "mix") == []
    assert _calls(rig, "composite")[0][1] == base


def test_render_main_subtitles(rig, monkeypatch, tmp_path, capsys):
    edit_dir, out_path = _paths(tmp_path)
    edl = {"subtitles": "subs.srt"}
    subs = edit_dir / "subs.srt"
    master = edit_dir / "master.srt"

    # (a) referenced file missing: warning and no subtitles
    text = _run(rig, monkeypatch, tmp_path, capsys, edl, "--no-loudnorm")
    assert _names(rig) == ["extract", "concat", "composite"]
    assert _calls(rig, "composite")[0][3] is None
    assert f"warning: subtitles path in EDL does not exist: {subs}" in text

    # (b) referenced file exists
    subs.write_text("1\n00:00:00,000 --> 00:00:01,000\nHI\n")
    _run(rig, monkeypatch, tmp_path, capsys, edl, "--no-loudnorm")
    assert _names(rig) == ["extract", "concat", "composite"]
    assert _calls(rig, "composite")[0][3] == subs

    # (c) --no-subtitles alone
    _run(rig, monkeypatch, tmp_path, capsys, edl, "--no-loudnorm", "--no-subtitles")
    assert _names(rig) == ["extract", "concat", "composite"]
    assert _calls(rig, "composite")[0][3] is None

    # (d) --build-subtitles
    _run(rig, monkeypatch, tmp_path, capsys, edl, "--no-loudnorm", "--build-subtitles")
    assert _names(rig) == ["extract", "concat", "srt", "composite"]
    assert _calls(rig, "srt")[0] == ("srt", edl, edit_dir, master)
    assert _calls(rig, "composite")[0][3] == master

    # (e) --build-subtitles with --no-subtitles
    _run(
        rig, monkeypatch, tmp_path, capsys, edl,
        "--no-loudnorm", "--build-subtitles", "--no-subtitles",
    )
    assert _names(rig) == ["extract", "concat", "composite"]
    assert _calls(rig, "composite")[0][3] is None

    # (f) built subtitles with music and default loudness normalization
    rig["mix_result"] = True
    _run(
        rig, monkeypatch, tmp_path, capsys, {"music": {"file": "bed.mp3"}},
        "--build-subtitles",
    )
    assert _names(rig) == ["extract", "concat", "mix", "srt", "composite", "loudnorm"]
    composite = _calls(rig, "composite")[0]
    assert composite[3] == master
    assert composite[1] == edit_dir / "base_music.mp4"


def test_render_main_overlays_pass_through(rig, monkeypatch, tmp_path, capsys):
    overlay = {"file": "overlay_demo.mov", "start_in_output": 1.5, "duration": 2.0}
    _run(rig, monkeypatch, tmp_path, capsys, {"overlays": [overlay]}, "--no-loudnorm")
    assert _calls(rig, "composite")[0][2] == [overlay]

    _run(rig, monkeypatch, tmp_path, capsys, {"overlays": None}, "--no-loudnorm")
    assert _calls(rig, "composite")[0][2] == []
