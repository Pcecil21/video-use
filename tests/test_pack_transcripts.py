"""Tests locking in the existing behaviour of helpers/pack_transcripts.py.

Every transcript here is invented inline. Only binary-exact times are used
(multiples of 0.25) so the gap comparisons are exact.
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest


MODULE_PATH = Path(__file__).parents[1] / "helpers" / "pack_transcripts.py"
SPEC = importlib.util.spec_from_file_location("video_use_pack_transcripts", MODULE_PATH)
assert SPEC and SPEC.loader
pack_transcripts = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pack_transcripts)


def _word(text, start, end, speaker="speaker_0"):
    return {"type": "word", "text": text, "start": start, "end": end, "speaker_id": speaker}


def _spacing(start, end):
    return {"type": "spacing", "start": start, "end": end}


def _event(text, start, end):
    return {"type": "audio_event", "text": text, "start": start, "end": end}


def _hello_world_words():
    return [
        _word("Hello", 0.0, 0.25),
        _spacing(0.25, 1.0),
        _word("world", 1.0, 1.5),
    ]


def _run_main(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["pack_transcripts.py", *args])
    pack_transcripts.main()


def test_pack_transcripts_format_time_and_duration():
    assert pack_transcripts.format_time(0) == "000.00"
    assert pack_transcripts.format_time(5.5) == "005.50"
    assert pack_transcripts.format_time(123.456) == "123.46"

    assert pack_transcripts.format_duration(0) == "0.0s"
    assert pack_transcripts.format_duration(12.5) == "12.5s"
    assert pack_transcripts.format_duration(60) == "1m 00.0s"
    assert pack_transcripts.format_duration(125.5) == "2m 05.5s"


def test_pack_transcripts_groups_on_silence_threshold():
    group = pack_transcripts.group_into_phrases

    # A 0.75s spacing entry is above the default 0.5s threshold.
    assert group(_hello_world_words()) == [
        {"start": 0.0, "end": 0.25, "text": "Hello", "speaker_id": "speaker_0"},
        {"start": 1.0, "end": 1.5, "text": "world", "speaker_id": "speaker_0"},
    ]

    # A gap of exactly the threshold breaks (>=), with no spacing entry.
    at_threshold = group([_word("a", 0.0, 0.25), _word("b", 0.75, 1.0)])
    assert at_threshold == [
        {"start": 0.0, "end": 0.25, "text": "a", "speaker_id": "speaker_0"},
        {"start": 0.75, "end": 1.0, "text": "b", "speaker_id": "speaker_0"},
    ]

    # A gap below the threshold does not break.
    below = group([_word("a", 0.0, 0.25), _word("b", 0.5, 0.75)])
    assert below == [
        {"start": 0.0, "end": 0.75, "text": "a b", "speaker_id": "speaker_0"},
    ]

    # A larger custom threshold keeps the 0.75s gap inside one phrase.
    custom = group(_hello_world_words(), silence_threshold=1.0)
    assert custom == [
        {"start": 0.0, "end": 1.5, "text": "Hello world", "speaker_id": "speaker_0"},
    ]

    assert group([]) == []


def test_pack_transcripts_breaks_on_speaker_change():
    group = pack_transcripts.group_into_phrases

    changed = group([
        _word("Hi", 0.0, 0.25, "speaker_0"),
        _word("there", 0.25, 0.5, "speaker_1"),
    ])
    assert changed == [
        {"start": 0.0, "end": 0.25, "text": "Hi", "speaker_id": "speaker_0"},
        {"start": 0.25, "end": 0.5, "text": "there", "speaker_id": "speaker_1"},
    ]

    same = group([
        _word("Hi", 0.0, 0.25, "speaker_0"),
        _word("there", 0.25, 0.5, "speaker_0"),
    ])
    assert same == [
        {"start": 0.0, "end": 0.5, "text": "Hi there", "speaker_id": "speaker_0"},
    ]


def test_pack_transcripts_audio_events_and_punctuation():
    group = pack_transcripts.group_into_phrases

    # Audio events are wrapped in parentheses exactly once.
    bare = group([_event("laughter", 1.0, 1.25)])
    assert bare == [
        {"start": 1.0, "end": 1.25, "text": "(laughter)", "speaker_id": None},
    ]
    wrapped = group([_event("(applause)", 1.0, 1.25)])
    assert [p["text"] for p in wrapped] == ["(applause)"]
    mixed = group([_word("Hi", 0.0, 0.25), _event("laughter", 0.25, 0.5)])
    assert [p["text"] for p in mixed] == ["Hi (laughter)"]

    # The space before , . ? ! is removed.
    punctuated = group([
        _word("Hi", 0.0, 0.25),
        _word(",", 0.25, 0.5),
        _word("there", 0.5, 0.75),
        _word(".", 0.75, 1.0),
    ])
    assert punctuated == [
        {"start": 0.0, "end": 1.0, "text": "Hi, there.", "speaker_id": "speaker_0"},
    ]
    questions = group([
        _word("Really", 0.0, 0.25),
        _word("?", 0.25, 0.5),
        _word("Yes", 0.5, 0.75),
        _word("!", 0.75, 1.0),
    ])
    assert [p["text"] for p in questions] == ["Really? Yes!"]

    # A word with no start is ignored.
    missing_start = group([
        _word("Hi", 0.0, 0.25),
        {"type": "word", "text": "lost", "end": 0.5, "speaker_id": "speaker_0"},
        _word("there", 0.25, 0.5),
    ])
    assert missing_start == [
        {"start": 0.0, "end": 0.5, "text": "Hi there", "speaker_id": "speaker_0"},
    ]
    assert group([{"type": "word", "text": "lost", "end": 0.5}]) == []

    # A phrase whose entries all have blank text produces no phrase.
    assert group([_word("", 0.0, 0.25), _word("   ", 0.25, 0.5)]) == []
    blank_then_real = group([
        _word(" ", 0.0, 0.25),
        _spacing(0.25, 1.0),
        _word("world", 1.0, 1.5),
    ])
    assert blank_then_real == [
        {"start": 1.0, "end": 1.5, "text": "world", "speaker_id": "speaker_0"},
    ]


def test_pack_transcripts_render_markdown_layout():
    with_speaker = {"start": 0.0, "end": 0.25, "text": "Hello", "speaker_id": "speaker_0"}
    without_speaker = {"start": 0.5, "end": 0.75, "text": "there", "speaker_id": None}

    markdown = pack_transcripts.render_markdown(
        [("clip_a", 0.5, [with_speaker, without_speaker]), ("empty", 0.0, [])],
        0.5,
    )
    lines = markdown.split("\n")

    assert lines[0] == "# Packed transcripts"
    summary = [line for line in lines if line.startswith("Phrase-level, grouped on silences")]
    assert len(summary) == 1
    assert "0.5s" in summary[0]

    assert "## clip_a  (duration: 0.5s, 2 phrases)" in lines
    assert "  [000.00-000.25] S0 Hello" in lines
    assert "  [000.50-000.75] there" in lines

    empty_index = lines.index("## empty  (duration: 0.0s, 0 phrases)")
    assert lines[empty_index + 1] == "  _no speech detected_"

    assert markdown.endswith("\n")


def test_pack_transcripts_main_writes_packed_file(tmp_path, monkeypatch, capsys):
    edit_dir = tmp_path / "edit"
    transcripts_dir = edit_dir / "transcripts"
    transcripts_dir.mkdir(parents=True)
    take = transcripts_dir / "take1.json"
    take.write_text(json.dumps({"words": _hello_world_words()}))
    packed = edit_dir / "takes_packed.md"

    _run_main(monkeypatch, "--edit-dir", str(edit_dir))

    assert packed.is_file()
    assert "## take1  (duration: 1.5s, 2 phrases)" in packed.read_text(encoding="utf-8")
    first_line = capsys.readouterr().out.splitlines()[0]
    assert first_line.startswith("packed 1 transcripts")

    # With -o the file goes to the given path and the default is not created.
    packed.unlink()
    out_path = tmp_path / "out.md"
    _run_main(monkeypatch, "--edit-dir", str(edit_dir), "-o", str(out_path))

    assert out_path.is_file()
    assert "## take1  (duration: 1.5s, 2 phrases)" in out_path.read_text(encoding="utf-8")
    assert not packed.exists()
    assert capsys.readouterr().out.splitlines()[0].startswith("packed 1 transcripts")

    name, duration, phrases = pack_transcripts.pack_one_file(take, 0.5)
    assert (name, duration) == ("take1", 1.5)
    assert phrases == [
        {"start": 0.0, "end": 0.25, "text": "Hello", "speaker_id": "speaker_0"},
        {"start": 1.0, "end": 1.5, "text": "world", "speaker_id": "speaker_0"},
    ]

    no_words = tmp_path / "name.json"
    no_words.write_text(json.dumps({"words": []}))
    assert pack_transcripts.pack_one_file(no_words, 0.5) == ("name", 0.0, [])


def test_pack_transcripts_main_missing_inputs_exit_messages(tmp_path, monkeypatch):
    edit_dir = tmp_path / "edit"
    edit_dir.mkdir()
    packed = edit_dir / "takes_packed.md"

    with pytest.raises(SystemExit) as no_dir:
        _run_main(monkeypatch, "--edit-dir", str(edit_dir))
    assert isinstance(no_dir.value.code, str)
    assert no_dir.value.code.startswith("no transcripts directory at ")
    assert not packed.exists()

    (edit_dir / "transcripts").mkdir()
    with pytest.raises(SystemExit) as no_files:
        _run_main(monkeypatch, "--edit-dir", str(edit_dir))
    assert isinstance(no_files.value.code, str)
    assert no_files.value.code.startswith("no .json files in ")
    assert not packed.exists()
