"""End-to-end tests for helpers/timeline_view.py render_timeline.

extract_frames and compute_envelope are replaced with synthetic fakes, so
ffmpeg never runs. All inputs are invented values.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

HELPER = Path(__file__).resolve().parent.parent / "helpers" / "timeline_view.py"
PANEL = (28, 28, 34)
VIDEO = Path("talk.mp4")


def _load_module():
    spec = importlib.util.spec_from_file_location("video_use_render_timeline", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def tv(monkeypatch):
    module = _load_module()
    state = {"size": (320, 180), "frames": [], "envelopes": []}

    def fake_extract_frames(video, start, end, n, dest_dir):
        state["frames"].append((video, start, end, n))
        paths = []
        for i in range(n):
            p = Path(dest_dir) / f"f_{i:03d}.jpg"
            Image.new("RGB", state["size"], (90, 120, 150)).save(p, "JPEG")
            paths.append(p)
        return paths

    def fake_compute_envelope(video, start, end, samples=2000):
        state["envelopes"].append((video, start, end, samples))
        return np.abs(np.sin(np.linspace(0, 6, 400)))

    monkeypatch.setattr(module, "extract_frames", fake_extract_frames)
    monkeypatch.setattr(module, "compute_envelope", fake_compute_envelope)
    module.state = state
    return module


def _colors(img, box):
    crop = img.crop(box)
    colors = crop.getcolors(crop.width * crop.height)
    assert colors is not None
    return colors


def test_render_timeline_writes_a_png_with_the_standard_canvas(tv, tmp_path, capsys):
    out = tmp_path / "deep" / "dir" / "view.png"
    tv.render_timeline(VIDEO, 0.0, 8.0, out, 4, None)

    assert out.exists()
    with Image.open(out) as img:
        assert img.format == "PNG"
        assert img.size == (1920, 540)
    assert tv.state["frames"] == [(Path("talk.mp4"), 0.0, 8.0, 4)]

    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    assert lines[0] == "extracting 4 frames from 0.00s to 8.00s"
    prefix = "saved: " + str(out) + "  ("
    assert lines[1].startswith(prefix)
    assert lines[1].endswith(" KB)")
    number = lines[1][len(prefix):-len(" KB)")]
    assert number.isdigit()
    assert int(number) == out.stat().st_size // 1024


def test_render_timeline_canvas_widens_for_many_frames(tv, tmp_path):
    out = tmp_path / "many.png"
    tv.render_timeline(VIDEO, 0.0, 8.0, out, 12, None)

    with Image.open(out) as img:
        assert img.size == (12 * 320 + 11 * 4 + 100, 540)
    assert len(tv.state["envelopes"]) == 1
    assert tv.state["envelopes"][0][3] == 12 * (320 + 4)


def test_render_timeline_portrait_frames_stay_on_the_minimum_canvas(tv, tmp_path):
    tv.state["size"] = (180, 320)
    out = tmp_path / "portrait.png"
    tv.render_timeline(VIDEO, 0.0, 8.0, out, 4, None)

    with Image.open(out) as img:
        assert img.size == (1920, 540)
    assert int(180 * 180 / 320) == 101
    assert tv.state["envelopes"][0][3] == 4 * (101 + 4)


def test_render_timeline_envelope_is_requested_for_the_strip_width(tv, tmp_path):
    out = tmp_path / "strip.png"
    tv.render_timeline(VIDEO, 1.0, 5.0, out, 4, None)

    assert tv.state["envelopes"] == [(Path("talk.mp4"), 1.0, 5.0, 4 * (320 + 4))]


def test_render_timeline_envelope_has_a_floor_of_200_samples(tv, tmp_path):
    tv.state["size"] = (100, 180)
    out = tmp_path / "tiny.png"
    tv.render_timeline(VIDEO, 0.0, 2.0, out, 1, None)

    assert tv.state["frames"] == [(Path("talk.mp4"), 0.0, 2.0, 1)]
    assert len(tv.state["envelopes"]) == 1
    assert tv.state["envelopes"][0][3] == 200


def test_render_timeline_transcript_adds_labels_and_silence_legend(tv, tmp_path):
    transcript = tmp_path / "talk.json"
    transcript.write_text(json.dumps({
        "words": [
            {"type": "word", "text": "hello", "start": 0.5, "end": 1.0},
            {"type": "word", "text": "world", "start": 5.0, "end": 5.6},
        ]
    }))
    plain_out = tmp_path / "plain.png"
    words_out = tmp_path / "words.png"
    tv.render_timeline(VIDEO, 0.0, 8.0, plain_out, 4, None)
    tv.render_timeline(VIDEO, 0.0, 8.0, words_out, 4, transcript)

    with Image.open(plain_out) as a, Image.open(words_out) as b:
        plain = a.convert("RGB")
        words = b.convert("RGB")

    assert plain.size == (1920, 540)
    assert words.size == (1920, 540)

    # Inside the long silence (3.0 s), just under the panel's top edge.
    assert plain.getpixel((536, 254)) == PANEL
    assert words.getpixel((536, 254)) != PANEL

    # Between the two silences (0.75 s): never shaded.
    assert plain.getpixel((172, 254)) == PANEL
    assert words.getpixel((172, 254)) == PANEL

    label_box = (160, 232, 260, 246)
    assert len(_colors(plain, label_box)) == 1
    assert len(_colors(words, label_box)) > 1

    legend_box = (50, 510, 450, 535)
    assert len(_colors(plain, legend_box)) == 1
    assert len(_colors(words, legend_box)) > 1


def test_render_timeline_missing_transcript_file_is_treated_as_no_words(tv, tmp_path):
    missing = tmp_path / "nope.json"
    none_out = tmp_path / "none.png"
    missing_out = tmp_path / "missing.png"
    tv.render_timeline(VIDEO, 0.0, 8.0, none_out, 4, None)
    tv.render_timeline(VIDEO, 0.0, 8.0, missing_out, 4, missing)

    assert not missing.exists()
    with Image.open(none_out) as a, Image.open(missing_out) as b:
        assert b.format == "PNG"
        assert b.size == (1920, 540)
        assert a.convert("RGB").tobytes() == b.convert("RGB").tobytes()
