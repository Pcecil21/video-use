"""Tests locking in the existing behaviour of the caption helpers in helpers/render.py.

Covers _srt_timestamp, _words_in_range and build_master_srt. Every EDL and
transcript here is invented inline and written under tmp_path. No ffmpeg, no
network, no real media.

The SRT file is compared as raw bytes. build_master_srt writes it with
Path.write_text in text mode, so each "\n" in the pinned lines reaches disk as
os.linesep: LF bytes on POSIX hosts and CRLF bytes on Windows. _srt_bytes
applies exactly that translation and nothing else, so the wrong line ending for
the host, a missing trailing newline or any other stray byte fails the test.
"""

import importlib.util
import json
import os
import sys
from pathlib import Path


MODULE_NAME = "video_use_master_srt"
MODULE_PATH = Path(__file__).resolve().parents[1] / "helpers" / "render.py"
SPEC = importlib.util.spec_from_file_location(MODULE_NAME, MODULE_PATH)
assert SPEC and SPEC.loader
render = importlib.util.module_from_spec(SPEC)
sys.modules[MODULE_NAME] = render
SPEC.loader.exec_module(render)

ARROW = "→"


def _word(text, start, end):
    return {"type": "word", "text": text, "start": start, "end": end}


def _spacing(start, end):
    return {"type": "spacing", "text": " ", "start": start, "end": end}


def _event(text, start, end):
    return {"type": "audio_event", "text": text, "start": start, "end": end}


def _write_transcript(edit_dir, name, words):
    transcripts_dir = edit_dir / "transcripts"
    transcripts_dir.mkdir(parents=True, exist_ok=True)
    (transcripts_dir / f"{name}.json").write_text(json.dumps({"words": words}))


def _srt_bytes(text):
    """Exact bytes a text-mode write of `text` leaves on disk on this host."""
    return text.replace("\n", os.linesep).encode("ascii")


def _texts(words):
    return [w["text"] for w in words]


def test_master_srt_timestamp_formats_known_values():
    expected = [
        (0, "00:00:00,000"),
        (0.0, "00:00:00,000"),
        (1.5, "00:00:01,500"),
        (1.234, "00:00:01,234"),
        (61.234, "00:01:01,234"),
        (3599.999, "00:59:59,999"),
        (3600, "01:00:00,000"),
        (3600.001, "01:00:00,001"),
    ]
    for seconds, text in expected:
        assert render._srt_timestamp(seconds) == text, seconds


def test_master_srt_words_in_range_overlap_and_filters():
    transcript = {
        "words": [
            _word("a", 0.0, 1.0),
            _spacing(1.0, 1.1),
            _word("b", 1.5, 2.5),
            _word("c", 2.0, 3.0),
            {"type": "word", "text": "no-end", "start": 0.5},
            {"type": "word", "text": "no-start", "end": 0.5},
            _event("[music]", 0.2, 0.8),
        ]
    }

    # A word is skipped when its end <= t_start or its start >= t_end.
    assert _texts(render._words_in_range(transcript, 0.0, 1.0)) == ["a"]
    assert _texts(render._words_in_range(transcript, 1.0, 2.0)) == ["b"]
    assert _texts(render._words_in_range(transcript, 2.0, 3.0)) == ["b", "c"]
    assert _texts(render._words_in_range(transcript, 1.5, 2.5)) == ["b", "c"]
    # Spacing, audio events and words missing start or end are omitted.
    assert _texts(render._words_in_range(transcript, 0.0, 3.0)) == ["a", "b", "c"]
    assert render._words_in_range(transcript, 10, 11) == []
    assert render._words_in_range({}, 0, 1) == []


def test_master_srt_builds_cues_and_skips_missing_transcript(tmp_path, capsys):
    edit_dir = tmp_path / "edit"
    _write_transcript(
        edit_dir,
        "clip-a",
        [
            _word("Hello", 0.0, 0.4),
            _spacing(0.4, 0.5),
            _word("world", 0.5, 0.9),
            _event("[laugh]", 0.9, 1.0),
            _word("now.", 1.0, 1.4),
            _word("Yes", 1.5, 1.8),
            _word("  later  ", 5.0, 5.5),  # outside the clip-a segment
        ],
    )
    _write_transcript(
        edit_dir,
        "clip-b",
        [
            _word("Thanks,", 10.0, 10.4),
            _word("friend", 10.5, 11.0),
        ],
    )
    # No clip-c.json: that segment is skipped but still advances the offset.
    edl = {
        "sources": {"clip-a": "a.mp4", "clip-b": "b.mp4", "clip-c": "c.mp4"},
        "ranges": [
            {"source": "clip-a", "start": 0.0, "end": 2.0},
            {"source": "clip-c", "start": 0.0, "end": 1.5},
            {"source": "clip-b", "start": 10.0, "end": 12.0},
        ],
    }
    out_path = edit_dir / "master.srt"

    render.build_master_srt(edl, edit_dir, out_path)

    expected = "\n".join(
        [
            "1",
            "00:00:00,000 --> 00:00:00,900",
            "HELLO WORLD",
            "",
            "2",
            "00:00:01,000 --> 00:00:01,400",
            "NOW.",
            "",
            "3",
            "00:00:01,500 --> 00:00:01,800",
            "YES",
            "",
            "4",
            "00:00:03,500 --> 00:00:03,900",
            "THANKS",
            "",
            "5",
            "00:00:04,000 --> 00:00:04,500",
            "FRIEND",
            "",
        ]
    )
    content = out_path.read_bytes()
    assert content == _srt_bytes(expected)
    assert content.endswith(_srt_bytes("FRIEND\n"))
    assert b"LATER" not in content

    stdout_lines = capsys.readouterr().out.splitlines()
    assert "  no transcript for clip-c, skipping captions for this segment" in stdout_lines
    assert stdout_lines[-1].startswith(f"master SRT {ARROW} master.srt (5 cues)")


def test_master_srt_zero_length_word_inside_segment_gets_minimum_duration(tmp_path, capsys):
    edit_dir = tmp_path / "edit"
    # 1.5 is strictly inside 1.0-2.0, so the zero-length word is kept.
    _write_transcript(edit_dir, "clip-z", [_word("Hi", 1.5, 1.5)])
    edl = {
        "sources": {"clip-z": "z.mp4"},
        "ranges": [{"source": "clip-z", "start": 1.0, "end": 2.0}],
    }
    out_path = edit_dir / "master.srt"

    render.build_master_srt(edl, edit_dir, out_path)

    assert out_path.read_bytes() == _srt_bytes(
        "1\n00:00:00,500 --> 00:00:00,900\nHI\n"
    )
    capsys.readouterr()
