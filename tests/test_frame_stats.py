"""Pin how grade._sample_frame_stats turns signalstats metadata into numbers.

A fake ffmpeg run writes invented metadata text into the module's temporary
metadata file, so no ffmpeg or ffprobe is ever started.
"""

import importlib.util
import os
from pathlib import Path

import pytest


MODULE_PATH = Path(__file__).resolve().parents[1] / "helpers" / "grade.py"
MARKER = "metadata=print:file="
NEUTRAL = {"y_mean": 0.5, "y_std": 0.18, "sat_mean": 0.25}


def _load_grade():
    spec = importlib.util.spec_from_file_location("video_use_frame_stats", MODULE_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def lines(bit_depth=None, yavg=(), ymin=(), ymax=(), satavg=()):
    out = []
    if bit_depth is not None:
        out.append(f"lavfi.signalstats.YBITDEPTH={bit_depth}")
    for key, values in (("YAVG", yavg), ("YMIN", ymin), ("YMAX", ymax), ("SATAVG", satavg)):
        for value in values:
            out.append(f"lavfi.signalstats.{key}={value}")
    return "\n".join(out) + ("\n" if out else "")


def _metadata_name(cmd):
    vf = cmd[cmd.index("-vf") + 1]
    return vf.split(MARKER, 1)[1]


class Harness:
    def __init__(self, module, monkeypatch):
        self.module = module
        self.sub = module.subprocess
        self.monkeypatch = monkeypatch
        self.text = ""
        self.calls = []
        self.paths = []
        monkeypatch.setattr(module, "_is_still_image", lambda path: False)
        monkeypatch.setattr(self.sub, "run", self.fake_run)

    def fake_run(self, cmd, **kwargs):
        self.calls.append((cmd, kwargs))
        path = os.path.join(kwargs["cwd"], _metadata_name(cmd))
        self.paths.append(path)
        with open(path, "w") as handle:
            handle.write(self.text)

    def stats(self, text, start=0.0, duration=2.0, **kwargs):
        self.text = text
        return self.module._sample_frame_stats(Path("clip.mp4"), start, duration, **kwargs)


@pytest.fixture
def harness(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    return Harness(_load_grade(), monkeypatch)


def test_frame_stats_eight_bit_values_are_normalised_by_255(harness):
    result = harness.stats(
        lines(8, yavg=(100, 140), ymin=(16, 20), ymax=(235, 225), satavg=(40, 60))
    )
    assert result["y_mean"] == pytest.approx(120 / 255)
    assert result["y_std"] == pytest.approx(((230 - 18) / 255) / 4)
    assert result["sat_mean"] == pytest.approx(50 / 255)


def test_frame_stats_ten_bit_values_are_normalised_by_1023(harness):
    result = harness.stats(lines(10, yavg=(512,), ymin=(64,), ymax=(940,), satavg=(100,)))
    assert result["y_mean"] == pytest.approx(512 / 1023)
    assert result["y_std"] == pytest.approx(((940 - 64) / 1023) / 4)
    assert result["sat_mean"] == pytest.approx(100 / 1023)


def test_frame_stats_missing_keys_fall_back_per_field(harness):
    result = harness.stats("lavfi.signalstats.YAVG=51\n")
    assert set(result) == {"y_mean", "y_std", "sat_mean"}
    assert result["y_mean"] == pytest.approx(51 / 255)
    assert result["y_std"] == pytest.approx(0.7 / 4)
    assert result["sat_mean"] == 0.25

    only_min = harness.stats(lines(yavg=(51,), ymin=(16,)))
    assert set(only_min) == {"y_mean", "y_std", "sat_mean"}
    assert only_min["y_std"] == pytest.approx(0.7 / 4)
    assert only_min["sat_mean"] == 0.25

    only_max = harness.stats(lines(yavg=(51,), ymax=(235,)))
    assert set(only_max) == {"y_mean", "y_std", "sat_mean"}
    assert only_max["y_std"] == pytest.approx(0.7 / 4)
    assert only_max["sat_mean"] == 0.25


def test_frame_stats_no_samples_returns_neutral_defaults(harness):
    assert harness.stats("") == NEUTRAL
    assert harness.stats(lines(8, ymin=(16, 20))) == NEUTRAL


def test_frame_stats_unparseable_values_are_skipped(harness):
    text = "\n".join([
        "lavfi.signalstats.YBITDEPTH=8",
        "lavfi.signalstats.YAVG=abc",
        "lavfi.signalstats.YAVG=102",
        "lavfi.signalstats.YAVG",
        "frame:0 pts:0",
    ]) + "\n"
    result = harness.stats(text)
    assert result["y_mean"] == pytest.approx(102 / 255)


@pytest.mark.parametrize(
    "duration, extra, expected",
    [
        (10.0, {}, "fps=1.00,signalstats,"),
        (0.05, {}, "fps=10.00,signalstats,"),
        (100.0, {}, "fps=0.50,signalstats,"),
        (4.0, {}, "fps=2.50,signalstats,"),
        (4.0, {"n_samples": 6}, "fps=1.50,signalstats,"),
        (0.5, {"n_samples": 2}, "fps=4.00,signalstats,"),
    ],
)
def test_frame_stats_sampling_rate_is_clamped(harness, duration, extra, expected):
    harness.stats(lines(8, yavg=(100,)), duration=duration, **extra)
    assert len(harness.calls) == 1
    cmd, _ = harness.calls[0]
    vf = cmd[cmd.index("-vf") + 1]
    assert vf.split(MARKER, 1)[0] == expected


def test_frame_stats_seeks_and_limits_the_sampled_range(harness, tmp_path):
    harness.stats(lines(8, yavg=(100,)), start=12.5, duration=3.0)
    assert len(harness.calls) == 1
    cmd, kwargs = harness.calls[0]
    assert cmd[:6] == ["ffmpeg", "-y", "-hide_banner", "-nostats", "-ss", "12.500"]
    assert cmd[cmd.index("-t") + 1] == "3.000"
    assert cmd[-3:] == ["-f", "null", "-"]
    assert kwargs["check"] is True
    assert cmd[cmd.index("-i") + 1] == str((tmp_path / "clip.mp4").resolve())

    name = _metadata_name(cmd)
    assert name
    assert name == os.path.basename(name)
    written = os.path.join(kwargs["cwd"], name)
    assert harness.paths == [written]
    assert os.path.dirname(written) == kwargs["cwd"]


def test_frame_stats_metadata_file_is_removed_afterwards_even_on_failure(harness):
    harness.stats(lines(8, yavg=(100,)))
    assert len(harness.paths) == 1
    assert not os.path.exists(harness.paths[0])

    recorded = []

    def boom(cmd, **kwargs):
        recorded.append(os.path.join(kwargs["cwd"], _metadata_name(cmd)))
        raise OSError("ffmpeg exploded")

    harness.monkeypatch.setattr(harness.sub, "run", boom)
    with pytest.raises(OSError) as excinfo:
        harness.stats("")
    assert str(excinfo.value) == "ffmpeg exploded"
    assert len(recorded) == 1
    assert not os.path.exists(recorded[0])
