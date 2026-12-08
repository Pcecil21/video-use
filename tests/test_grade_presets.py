"""Lock in the named grade presets and render.py's small, deterministic helpers.

Covers grade.get_preset / grade.PRESETS and, in helpers/render.py,
resolve_grade_filter, resolve_path and the run() command echo. No ffmpeg,
no ffprobe, no network: subprocess.run is always replaced through
monkeypatch, and render.get_preset is always replaced before
resolve_grade_filter is exercised (render.py silently falls back to a stub
get_preset when `from grade import ...` fails, so the real binding depends on
sys.path and test order).
"""

import importlib.util
import subprocess
from pathlib import Path

import pytest


HELPERS_DIR = Path(__file__).parents[1] / "helpers"


def _load(module_name, file_name):
    spec = importlib.util.spec_from_file_location(module_name, HELPERS_DIR / file_name)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


grade = _load("video_use_grade_presets", "grade.py")
render = _load("video_use_render_grade_presets", "render.py")


def _install_fake_get_preset(monkeypatch):
    calls = []

    def fake_get_preset(name):
        calls.append(name)
        if name == "unknown_one":
            raise KeyError(name)
        return "FAKE:" + name

    monkeypatch.setattr(render, "get_preset", fake_get_preset)
    return calls


def _install_fake_run(monkeypatch, exc=None):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        if exc is not None:
            raise exc
        return None

    monkeypatch.setattr(render.subprocess, "run", fake_run)
    return calls


def test_grade_presets_named_presets_return_pinned_filters():
    assert grade.get_preset("subtle") == "eq=contrast=1.03:saturation=0.98"
    assert grade.get_preset("none") == ""
    assert grade.get_preset("neutral_punch") == (
        "eq=contrast=1.06:brightness=0.0:saturation=1.0,"
        "curves=master='0/0 0.25/0.23 0.75/0.77 1/1'"
    )
    warm = grade.get_preset("warm_cinematic")
    assert warm.startswith(
        "eq=contrast=1.12:brightness=-0.02:saturation=0.88,colorbalance="
    )
    assert warm.endswith("curves=master='0/0 0.25/0.22 0.75/0.78 1/1'")
    assert sorted(grade.PRESETS) == [
        "neutral_punch",
        "none",
        "subtle",
        "warm_cinematic",
    ]


def test_grade_presets_unknown_name_raises_keyerror_with_sorted_list():
    with pytest.raises(KeyError) as exc:
        grade.get_preset("bogus")
    assert exc.value.args[0] == (
        "unknown preset 'bogus'. Available: "
        "neutral_punch, none, subtle, warm_cinematic"
    )

    with pytest.raises(KeyError):
        grade.get_preset("Subtle")


def test_grade_presets_resolve_grade_filter_empty_auto_and_raw(monkeypatch):
    calls = _install_fake_get_preset(monkeypatch)

    assert render.resolve_grade_filter(None) == ""
    assert render.resolve_grade_filter("") == ""
    assert render.resolve_grade_filter("auto") == "__AUTO__"
    assert render.resolve_grade_filter("eq=contrast=1.1") == "eq=contrast=1.1"
    assert (
        render.resolve_grade_filter("eq=contrast=1.1,hue=s=0")
        == "eq=contrast=1.1,hue=s=0"
    )
    assert calls == []

    assert render.resolve_grade_filter("Auto") == "FAKE:Auto"
    assert calls == ["Auto"]


def test_grade_presets_resolve_grade_filter_preset_names_use_get_preset(
    monkeypatch, capsys
):
    calls = _install_fake_get_preset(monkeypatch)

    assert render.resolve_grade_filter("my-preset_2") == "FAKE:my-preset_2"
    assert calls == ["my-preset_2"]
    capsys.readouterr()

    assert render.resolve_grade_filter("unknown_one") == "unknown_one"
    out = capsys.readouterr().out
    assert out == "warning: unknown preset 'unknown_one', using as raw filter\n"
    assert calls == ["my-preset_2", "unknown_one"]


def test_grade_presets_resolve_path_absolute_and_relative(tmp_path):
    absolute = tmp_path / "abs.mp4"
    assert render.resolve_path(str(absolute), tmp_path / "other") == absolute

    assert (
        render.resolve_path("clips/../b.mp4", tmp_path)
        == (tmp_path / "b.mp4").resolve()
    )
    assert (
        render.resolve_path("sub/c.mp4", tmp_path)
        == (tmp_path / "sub" / "c.mp4").resolve()
    )


def test_grade_presets_run_echoes_first_six_arguments_and_checks(
    monkeypatch, capsys
):
    calls = _install_fake_run(monkeypatch)

    seven = ["a", "b", "c", "d", "e", "f", "g"]
    render.run(seven)
    assert capsys.readouterr().out == "  $ a b c d e f \u2026\n"

    six = ["a", "b", "c", "d", "e", "f"]
    render.run(six)
    assert capsys.readouterr().out == "  $ a b c d e f\n"

    mixed = ["x", 1, Path("p")]
    render.run(mixed)
    assert capsys.readouterr().out == "  $ x 1 p\n"

    quiet = ["a", "b"]
    render.run(quiet, quiet=True)
    assert capsys.readouterr().out == ""

    assert calls == [
        (["a", "b", "c", "d", "e", "f", "g"], {"check": True}),
        (["a", "b", "c", "d", "e", "f"], {"check": True}),
        (["x", 1, Path("p")], {"check": True}),
        (["a", "b"], {"check": True}),
    ]

    failing_calls = _install_fake_run(
        monkeypatch, exc=subprocess.CalledProcessError(3, ["z"])
    )
    with pytest.raises(subprocess.CalledProcessError) as exc:
        render.run(["z"], quiet=True)
    assert exc.value.returncode == 3
    assert failing_calls == [(["z"], {"check": True})]
    assert capsys.readouterr().out == ""
