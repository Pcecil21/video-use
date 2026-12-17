"""Decision-rule tests for grade.auto_grade_for_clip.

The frame sampler is replaced by fixed synthetic statistics, and the ffprobe
duration probe is replaced by a recording fake, so ffmpeg never runs.
"""

import importlib.util
from pathlib import Path

import pytest

GRADE_PATH = Path(__file__).resolve().parent.parent / "helpers" / "grade.py"

# U+2192 RIGHTWARDS ARROW, built from its code point so the source stays ASCII.
ARROW = chr(0x2192)

EXPECTED_CMD = [
    "ffprobe", "-v", "error",
    "-show_entries", "format=duration",
    "-of", "default=noprint_wrappers=1:nokey=1",
    "clip.mp4",
]


def _load_grade():
    spec = importlib.util.spec_from_file_location(
        "video_use_auto_grade_rules", GRADE_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def grade(monkeypatch):
    module = _load_grade()
    state = {
        "calls": [],
        "stats": {"y_mean": 0.48, "y_std": 0.18, "sat_mean": 0.25},
    }

    def fake_sampler(video, start, duration):
        state["calls"].append((video, start, duration))
        return state["stats"]

    monkeypatch.setattr(module, "_sample_frame_stats", fake_sampler)
    module.fake_state = state
    return module


@pytest.fixture
def decide(grade):
    def _decide(y_mean, y_std, sat_mean):
        grade.fake_state["stats"] = {
            "y_mean": y_mean, "y_std": y_std, "sat_mean": sat_mean,
        }
        return grade.auto_grade_for_clip(Path("clip.mp4"), 0.0, 5.0)[0]

    return _decide


def test_auto_grade_rules_balanced_clip_gets_the_baseline(decide):
    assert decide(0.48, 0.18, 0.25) == "eq=contrast=1.030:saturation=0.980"


def test_auto_grade_rules_flat_range_boosts_contrast(decide):
    assert decide(0.48, 0.125, 0.25) == "eq=contrast=1.080:saturation=0.980"
    assert decide(0.48, 0.15, 0.25) == "eq=contrast=1.047:saturation=0.980"
    assert decide(0.48, 0.05, 0.25) == "eq=contrast=1.080:saturation=0.980"
    assert decide(0.48, 0.17, 0.25) == "eq=contrast=1.030:saturation=0.980"
    assert decide(0.48, 0.162, 0.25) == "eq=contrast=1.031:saturation=0.980"
    assert decide(0.48, 0.1625, 0.25) == "eq=contrast=1.030:saturation=0.980"


def test_auto_grade_rules_dark_clip_lifts_gamma_and_bright_clip_pulls_back(decide):
    lifted_max = "eq=contrast=1.030:gamma=1.100:saturation=0.980"
    baseline = "eq=contrast=1.030:saturation=0.980"
    pulled = "eq=contrast=1.030:gamma=0.970:saturation=0.980"
    assert decide(0.30, 0.18, 0.25) == lifted_max
    assert decide(0.36, 0.18, 0.25) == "eq=contrast=1.030:gamma=1.060:saturation=0.980"
    assert decide(0.10, 0.18, 0.25) == lifted_max
    assert decide(0.419, 0.18, 0.25) == "eq=contrast=1.030:gamma=1.021:saturation=0.980"
    assert decide(0.42, 0.18, 0.25) == baseline
    assert decide(0.60, 0.18, 0.25) == baseline
    assert decide(0.601, 0.18, 0.25) == pulled
    assert decide(0.70, 0.18, 0.25) == pulled


def test_auto_grade_rules_saturation_steps(decide):
    boosted = "eq=contrast=1.030:saturation=1.040"
    default = "eq=contrast=1.030:saturation=0.980"
    held = "eq=contrast=1.030:saturation=0.960"
    assert decide(0.48, 0.18, 0.10) == boosted
    assert decide(0.48, 0.18, 0.179) == boosted
    assert decide(0.48, 0.18, 0.18) == default
    assert decide(0.48, 0.18, 0.38) == default
    assert decide(0.48, 0.18, 0.381) == held
    assert decide(0.48, 0.18, 0.45) == held


def test_auto_grade_rules_all_axes_together_stay_within_bounds(decide):
    assert decide(0.30, 0.125, 0.10) == "eq=contrast=1.080:gamma=1.100:saturation=1.040"
    assert decide(0.80, 0.18, 0.60) == "eq=contrast=1.030:gamma=0.970:saturation=0.960"


def test_auto_grade_rules_returns_stats_and_passes_range_to_the_sampler(grade):
    stats = {"y_mean": 0.48, "y_std": 0.18, "sat_mean": 0.25}
    grade.fake_state["stats"] = stats
    result = grade.auto_grade_for_clip(Path("clip.mp4"), 2.5, 7.0)
    assert result[1] is stats
    assert grade.fake_state["calls"] == [(Path("clip.mp4"), 2.5, 7.0)]


def test_auto_grade_rules_duration_probe_and_fallback(grade, monkeypatch):
    sub = grade.subprocess
    probes = []
    behaviour = {"mode": "ok", "output": b"12.5\n"}

    def fake_check_output(cmd, *args, **kwargs):
        probes.append(list(cmd))
        if behaviour["mode"] == "raise":
            raise OSError("synthetic probe failure")
        return behaviour["output"]

    monkeypatch.setattr(sub, "check_output", fake_check_output)
    calls = grade.fake_state["calls"]

    # (a) probed duration is used
    assert len(calls) == 0
    grade.auto_grade_for_clip(Path("clip.mp4"))
    assert len(calls) == 1
    assert calls[-1][2] == 12.5
    assert len(probes) == 1
    assert probes[0] == EXPECTED_CMD

    # (b) OSError falls back to 10 seconds
    behaviour["mode"] = "raise"
    grade.auto_grade_for_clip(Path("clip.mp4"))
    assert len(calls) == 2
    assert calls[-1][2] == 10.0
    assert len(probes) == 2
    assert probes[1] == EXPECTED_CMD

    # (c) non-numeric output falls back to 10 seconds
    behaviour["mode"] = "ok"
    behaviour["output"] = b"N/A\n"
    grade.auto_grade_for_clip(Path("clip.mp4"))
    assert len(calls) == 3
    assert calls[-1][2] == 10.0
    assert len(probes) == 3
    assert probes[2] == EXPECTED_CMD

    # (d) explicit duration skips the probe
    grade.auto_grade_for_clip(Path("clip.mp4"), duration=3.0)
    assert len(calls) == 4
    assert calls[-1][2] == 3.0
    assert len(probes) == 3

    # (e) zero duration is still explicit and skips the probe
    grade.auto_grade_for_clip(Path("clip.mp4"), duration=0.0)
    assert len(calls) == 5
    assert calls[-1][2] == 0.0
    assert len(probes) == 3

    # (f) the whole relative path is passed to ffprobe
    behaviour["output"] = b"12.5\n"
    nested = Path("clips/my clip.mp4")
    grade.auto_grade_for_clip(nested)
    assert len(calls) == 6
    assert calls[-1][2] == 12.5
    assert len(probes) == 4
    assert probes[3][:-1] == EXPECTED_CMD[:-1]
    assert len(probes[3]) == len(EXPECTED_CMD)
    assert probes[3][-1] == str(nested)


def _set_stats(grade, y_mean, y_std, sat_mean):
    grade.fake_state["stats"] = {
        "y_mean": y_mean, "y_std": y_std, "sat_mean": sat_mean,
    }


def test_auto_grade_rules_verbose_report(grade, capsys):
    grade.auto_grade_for_clip(Path("clip.mp4"), 0.0, 5.0, verbose=False)
    assert capsys.readouterr().out == ""

    grade.auto_grade_for_clip(Path("clip.mp4"), 0.0, 5.0, verbose=True)
    assert capsys.readouterr().out == (
        "  auto-grade stats:\n"
        "    y_mean=0.480  y_range=0.720  sat_mean=0.250\n"
        "    " + ARROW + " contrast=1.030  gamma=1.000  sat=0.980\n"
        "    " + ARROW + " filter: eq=contrast=1.030:saturation=0.980\n"
    )

    _set_stats(grade, 0.30, 0.125, 0.10)
    grade.auto_grade_for_clip(Path("clip.mp4"), 0.0, 5.0, verbose=True)
    assert capsys.readouterr().out == (
        "  auto-grade stats:\n"
        "    y_mean=0.300  y_range=0.500  sat_mean=0.100\n"
        "    " + ARROW + " contrast=1.080  gamma=1.100  sat=1.040\n"
        "    " + ARROW + " filter: eq=contrast=1.080:gamma=1.100:saturation=1.040\n"
    )

    _set_stats(grade, 0.36, 0.15, 0.25)
    grade.auto_grade_for_clip(Path("clip.mp4"), 0.0, 5.0, verbose=True)
    assert capsys.readouterr().out == (
        "  auto-grade stats:\n"
        "    y_mean=0.360  y_range=0.600  sat_mean=0.250\n"
        "    " + ARROW + " contrast=1.047  gamma=1.060  sat=0.980\n"
        "    " + ARROW + " filter: eq=contrast=1.047:gamma=1.060:saturation=0.980\n"
    )
