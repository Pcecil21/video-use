"""Tests for the two-pass loudnorm step in helpers/render.py.

ffmpeg is never run: render.subprocess.run is replaced (via monkeypatch) with a
recorder that returns canned stderr. All values are synthetic.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
import types
from pathlib import Path

MODULE_PATH = Path(__file__).parents[1] / "helpers" / "render.py"
SPEC = importlib.util.spec_from_file_location("video_use_loudnorm", MODULE_PATH)
assert SPEC and SPEC.loader
render = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(render)


SAMPLE_DATA = {
    "input_i": "-20.10",
    "input_tp": "-3.20",
    "input_lra": "7.50",
    "input_thresh": "-30.40",
    "output_i": "-14.02",
    "target_offset": "0.60",
}
SAMPLE = "[Parsed_loudnorm_0 @ 0x1] \n" + json.dumps(SAMPLE_DATA, indent=4) + "\n"

MEASURE_CMD = [
    "ffmpeg", "-y", "-hide_banner", "-nostats",
    "-i", "in.mp4",
    "-af", "loudnorm=I=-14.0:TP=-1.0:LRA=11.0:print_format=json",
    "-vn", "-f", "null", "-",
]
MEASURE_KWARGS = {"capture_output": True, "text": True}

SINGLE_PASS_CMD = [
    "ffmpeg", "-y", "-hide_banner", "-nostats",
    "-i", "in.mp4",
    "-c:v", "copy",
    "-af", "loudnorm=I=-14.0:TP=-1.0:LRA=11.0",
    "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
    "-movflags", "+faststart",
    "out.mp4",
]


def install_fake_run(monkeypatch, module, stderr_values):
    """Replace module.subprocess.run with a recorder; return the calls list."""
    calls = []
    remaining = list(stderr_values)

    def fake_run(cmd, **kwargs):
        calls.append((list(cmd), dict(kwargs)))
        stderr = remaining.pop(0) if remaining else ""
        return types.SimpleNamespace(stderr=stderr, stdout="", returncode=0)

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    return calls


def assert_encode_kwargs(kwargs):
    assert kwargs.get("check") is True
    assert kwargs.get("stdout") == subprocess.DEVNULL
    assert kwargs.get("stderr") == subprocess.PIPE


def test_loudnorm_measure_parses_json_block(monkeypatch):
    calls = install_fake_run(monkeypatch, render, [SAMPLE])

    result = render.measure_loudness(Path("in.mp4"))

    assert result == SAMPLE_DATA
    assert result["input_i"] == "-20.10"
    assert result["input_tp"] == "-3.20"
    assert result["input_lra"] == "7.50"
    assert result["input_thresh"] == "-30.40"
    assert result["output_i"] == "-14.02"
    assert result["target_offset"] == "0.60"
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert cmd == MEASURE_CMD
    assert kwargs == MEASURE_KWARGS


def test_loudnorm_measure_returns_none_for_unusable_output(monkeypatch):
    incomplete = copy.deepcopy(SAMPLE_DATA)
    del incomplete["target_offset"]
    incomplete_text = (
        "[Parsed_loudnorm_0 @ 0x1] \n" + json.dumps(incomplete, indent=4) + "\n"
    )
    json_part = incomplete_text[incomplete_text.index("{"): incomplete_text.rindex("}") + 1]
    assert json.loads(json_part) == incomplete

    for stderr in ["", "no json here", "} then {", "{ not valid json }", incomplete_text]:
        calls = install_fake_run(monkeypatch, render, [stderr])
        assert render.measure_loudness(Path("in.mp4")) is None, repr(stderr)
        assert len(calls) == 1, repr(stderr)


def test_loudnorm_two_pass_uses_measured_values(monkeypatch):
    calls = install_fake_run(monkeypatch, render, [SAMPLE])

    assert render.apply_loudnorm_two_pass(Path("in.mp4"), Path("out.mp4")) is True

    assert len(calls) == 2
    assert calls[0][0] == MEASURE_CMD
    assert calls[0][1] == MEASURE_KWARGS
    expected_filter = (
        "loudnorm=I=-14.0:TP=-1.0:LRA=11.0"
        ":measured_I=-20.10:measured_TP=-3.20:measured_LRA=7.50"
        ":measured_thresh=-30.40:offset=0.60:linear=true"
    )
    cmd, kwargs = calls[1]
    assert cmd == [
        "ffmpeg", "-y", "-hide_banner", "-nostats",
        "-i", "in.mp4",
        "-c:v", "copy",
        "-af", expected_filter,
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-movflags", "+faststart",
        "out.mp4",
    ]
    assert_encode_kwargs(kwargs)


def test_loudnorm_preview_is_single_pass(monkeypatch):
    calls = install_fake_run(monkeypatch, render, [])

    assert render.apply_loudnorm_two_pass(
        Path("in.mp4"), Path("out.mp4"), preview=True
    ) is True

    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert cmd == SINGLE_PASS_CMD
    assert not any("measured_" in part or "linear=true" in part for part in cmd)
    assert "null" not in cmd
    assert_encode_kwargs(kwargs)


def test_loudnorm_falls_back_to_single_pass_when_measurement_fails(monkeypatch, capsys):
    calls = install_fake_run(monkeypatch, render, ["no json here"])

    assert render.apply_loudnorm_two_pass(Path("in.mp4"), Path("out.mp4")) is True

    assert len(calls) == 2
    assert calls[0][0] == MEASURE_CMD
    assert calls[0][1] == MEASURE_KWARGS
    cmd, kwargs = calls[1]
    assert cmd == SINGLE_PASS_CMD
    assert_encode_kwargs(kwargs)
    assert "loudnorm measurement failed" in capsys.readouterr().out
