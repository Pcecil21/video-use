"""Tests for the command-line main() of helpers/grade.py (synthetic only; ffmpeg is never run)."""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

GRADE_PATH = Path(__file__).resolve().parent.parent / "helpers" / "grade.py"

AUTO_FILTER = "eq=contrast=1.030:saturation=0.980"
AUTO_STATS = {"y_mean": 0.5}
REQUIRED_MSG = (
    "input and -o/--output are required unless using --analyze/--print-preset/--list-presets"
)
ARROW = "\N{RIGHTWARDS ARROW}"  # U+2192
DASH = "\N{EM DASH}"  # U+2014


def _load_grade():
    spec = importlib.util.spec_from_file_location("video_use_grade_cli", GRADE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_GRADE = _load_grade()


@pytest.fixture
def cli(monkeypatch, tmp_path):
    grade = _GRADE
    calls = []
    state = {"auto_result": (AUTO_FILTER, dict(AUTO_STATS))}

    def apply_recorder(input_path, output_path, filter_string):
        calls.append(("apply", input_path, output_path, filter_string))

    def auto_recorder(video, start=0.0, duration=None, verbose=False):
        calls.append(("auto", video, verbose))
        return state["auto_result"]

    monkeypatch.setattr(grade, "apply_grade", apply_recorder)
    monkeypatch.setattr(grade, "auto_grade_for_clip", auto_recorder)

    inp = tmp_path / "in.mp4"
    inp.write_bytes(b"\x00")
    out = tmp_path / "o.mp4"

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["grade.py", *args])
        grade.main()

    return types.SimpleNamespace(
        grade=grade, calls=calls, state=state, inp=inp, out=out, run=run, tmp_path=tmp_path
    )


def _expected_grading(out, filter_line):
    return f"grading in.mp4 {ARROW} o.mp4\n  filter: {filter_line}\ndone: {out}\n"


def test_grade_cli_list_presets(cli, capsys):
    cli.run("--list-presets")
    captured = capsys.readouterr().out

    expected = ""
    for name, f in cli.grade.PRESETS.items():
        expected += f"{name}:\n"
        expected += f"  {f}\n" if f else "  (no filter)\n"
        expected += "\n"

    assert captured == expected
    assert captured.count("\n\n") == len(cli.grade.PRESETS)
    assert captured.startswith("subtle:\n  eq=contrast=1.03:saturation=0.98\n\n")
    assert captured.endswith("none:\n  (no filter)\n\n")
    assert cli.calls == []


def test_grade_cli_print_preset(cli, capsys):
    cli.run("--print-preset", "subtle")
    assert capsys.readouterr().out == "eq=contrast=1.03:saturation=0.98\n"

    cli.run("--print-preset", "none")
    assert capsys.readouterr().out == "\n"

    with pytest.raises(KeyError):
        cli.run("--print-preset", "nope")

    assert cli.calls == []


def test_grade_cli_analyze(cli, capsys):
    stats_text = json.dumps({"y_mean": 0.5}, indent=2)

    cli.run("--analyze", str(cli.inp))
    assert capsys.readouterr().out == f"\nfilter: {AUTO_FILTER}\nstats:  {stats_text}\n"
    assert len(cli.calls) == 1
    kind, video, verbose = cli.calls[0]
    assert kind == "auto"
    assert Path(video) == cli.inp
    assert verbose is True

    cli.calls.clear()
    cli.state["auto_result"] = ("", {"y_mean": 0.5})
    cli.run("--analyze", str(cli.inp))
    assert capsys.readouterr().out == f"\nfilter: (none)\nstats:  {stats_text}\n"
    assert [c[0] for c in cli.calls] == ["auto"]
    assert cli.calls[0][2] is True
    assert not any(c[0] == "apply" for c in cli.calls)

    missing = cli.tmp_path / "missing.mp4"
    cli.calls.clear()
    with pytest.raises(SystemExit) as excinfo:
        cli.run("--analyze", str(missing))
    assert excinfo.value.code == f"input not found: {missing}"
    assert cli.calls == []


def test_grade_cli_requires_input_and_output(cli, capsys):
    for args in ([], [str(cli.inp)], ["-o", str(cli.out)]):
        with pytest.raises(SystemExit) as excinfo:
            cli.run(*args)
        assert excinfo.value.code == 2
        assert REQUIRED_MSG in capsys.readouterr().err
    assert cli.calls == []


def test_grade_cli_input_not_found(cli):
    missing = cli.tmp_path / "absent.mp4"
    with pytest.raises(SystemExit) as excinfo:
        cli.run(str(missing), "-o", str(cli.out))
    assert excinfo.value.code == f"input not found: {missing}"
    assert cli.calls == []


def test_grade_cli_filter_preset_auto_precedence(cli, capsys):
    inp, out = cli.inp, cli.out
    copy_text = _expected_grading(out, f"(none {DASH} copy)")

    # (a) --filter beats --preset
    cli.run(str(inp), "-o", str(out), "--preset", "subtle", "--filter", "eq=contrast=1.1")
    assert cli.calls == [("apply", inp, out, "eq=contrast=1.1")]
    assert capsys.readouterr().out == _expected_grading(out, "eq=contrast=1.1")

    # (b) --preset alone
    cli.calls.clear()
    cli.run(str(inp), "-o", str(out), "--preset", "subtle")
    assert cli.calls == [("apply", inp, out, "eq=contrast=1.03:saturation=0.98")]
    capsys.readouterr()

    # (c) auto mode
    cli.calls.clear()
    cli.run(str(inp), "-o", str(out))
    assert [c[0] for c in cli.calls] == ["auto", "apply"]
    assert Path(cli.calls[0][1]) == inp
    assert cli.calls[0][2] is True
    assert cli.calls[1] == ("apply", inp, out, AUTO_FILTER)
    capsys.readouterr()

    # (d) --preset none
    cli.calls.clear()
    cli.run(str(inp), "-o", str(out), "--preset", "none")
    assert cli.calls == [("apply", inp, out, "")]
    assert capsys.readouterr().out == copy_text

    # (e) --filter ""
    cli.calls.clear()
    cli.run(str(inp), "-o", str(out), "--filter", "")
    assert cli.calls == [("apply", inp, out, "")]
    assert capsys.readouterr().out == copy_text

    # (f) empty --filter still beats --preset
    cli.calls.clear()
    cli.run(str(inp), "-o", str(out), "--filter", "", "--preset", "subtle")
    assert cli.calls == [("apply", inp, out, "")]
    assert capsys.readouterr().out == copy_text

    # (g) any PRESETS key is a valid choice
    cli.calls.clear()
    cli.run(str(inp), "-o", str(out), "--preset", "warm_cinematic")
    assert cli.calls == [("apply", inp, out, cli.grade.PRESETS["warm_cinematic"])]
    capsys.readouterr()


def test_grade_cli_long_filter_is_truncated_in_the_echo(cli, capsys):
    inp, out = cli.inp, cli.out

    long_filter = "eq=" + "a" * 200
    cli.run(str(inp), "-o", str(out), "--filter", long_filter)
    captured = capsys.readouterr().out
    assert cli.calls == [("apply", inp, out, long_filter)]
    assert captured == _expected_grading(out, long_filter[:120] + "...")
    assert long_filter not in captured

    exact = "eq=" + "b" * 117
    assert len(exact) == 120
    cli.calls.clear()
    cli.run(str(inp), "-o", str(out), "--filter", exact)
    captured = capsys.readouterr().out
    assert cli.calls == [("apply", inp, out, exact)]
    assert captured == _expected_grading(out, exact)
    assert "..." not in captured

    over = "eq=" + "c" * 118
    assert len(over) == 121
    cli.calls.clear()
    cli.run(str(inp), "-o", str(out), "--filter", over)
    assert cli.calls == [("apply", inp, out, over)]
    assert capsys.readouterr().out == _expected_grading(out, over[:120] + "...")


def test_grade_cli_rejects_unknown_preset_choice(cli, capsys):
    with pytest.raises(SystemExit) as excinfo:
        cli.run(str(cli.inp), "-o", str(cli.out), "--preset", "bogus")
    assert excinfo.value.code == 2
    assert "invalid choice: 'bogus'" in capsys.readouterr().err
    assert cli.calls == []
