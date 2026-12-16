"""helpers/transcribe.py: transcribe_one, the single-video transcription step.

Every test here is hermetic. The module is loaded by file path (with a fake
``requests`` module only when the real package is missing), and the four
helpers transcribe_one calls -- count_audio_tracks, extract_audio, peak_dbfs
and call_scribe -- are replaced with fakes. No ffmpeg, no ffprobe, no network,
no real API key and no .env file. Temporary directories are redirected into
pytest's tmp_path.
"""

import importlib.util
import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest


MODULE_PATH = Path(__file__).parents[1] / "helpers" / "transcribe.py"
API_KEY = "invented-key"
INVENTED_BYTES = b"RIFF-invented-audio-bytes"


@pytest.fixture
def transcribe(tmp_path, monkeypatch):
    """Load transcribe.py by path, with temp dirs redirected into tmp_path."""
    monkeypatch.setattr(sys, "dont_write_bytecode", True)

    if importlib.util.find_spec("requests") is None:
        fake_requests = types.ModuleType("requests")

        def fake_post(*args, **kwargs):
            raise AssertionError("network call attempted")

        fake_requests.post = fake_post
        monkeypatch.setitem(sys.modules, "requests", fake_requests)

    spec = importlib.util.spec_from_file_location(
        "video_use_transcribe_one", MODULE_PATH
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    original = module.tempfile.TemporaryDirectory

    def factory(*args, **kwargs):
        return original(dir=tmp_path)

    monkeypatch.setattr(module.tempfile, "TemporaryDirectory", factory)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    return module


def install_fakes(module, monkeypatch, tmp_path, *, tracks=1, peak=-20.0, payload=None):
    """Replace the four helpers with recording fakes and return the recorder."""
    rec = SimpleNamespace(
        count_calls=[],
        extract_calls=[],
        peak_calls=[],
        scribe_calls=[],
        payload={"words": [1, 2], "text": "hi"} if payload is None else payload,
    )

    def fake_count_audio_tracks(video):
        rec.count_calls.append(video)
        return tracks

    def fake_extract_audio(video, dest, audio_track=0):
        rec.extract_calls.append((video, dest, audio_track))
        assert dest.parent.parent == tmp_path
        dest.write_bytes(INVENTED_BYTES)

    def fake_peak_dbfs(audio):
        rec.peak_calls.append(audio)
        return peak

    def fake_call_scribe(audio, api_key, language=None, num_speakers=None):
        rec.scribe_calls.append((audio, api_key, language, num_speakers))
        assert audio.exists()
        assert audio.read_bytes() == INVENTED_BYTES
        return rec.payload

    monkeypatch.setattr(module, "count_audio_tracks", fake_count_audio_tracks)
    monkeypatch.setattr(module, "extract_audio", fake_extract_audio)
    monkeypatch.setattr(module, "peak_dbfs", fake_peak_dbfs)
    monkeypatch.setattr(module, "call_scribe", fake_call_scribe)
    return rec


def no_calls(rec):
    return not (rec.count_calls or rec.extract_calls or rec.peak_calls or rec.scribe_calls)


def transcript_files(edit_dir):
    tdir = edit_dir / "transcripts"
    return sorted(p.name for p in tdir.iterdir()) if tdir.exists() else []


def test_transcribe_one_cached_transcript_skips_extraction_and_upload(
    transcribe, tmp_path, monkeypatch, capsys
):
    edit_dir = tmp_path / "edit"
    cached = edit_dir / "transcripts" / "clip.json"
    cached.parent.mkdir(parents=True)
    cached.write_text("{}")

    rec = install_fakes(transcribe, monkeypatch, tmp_path)
    capsys.readouterr()
    result = transcribe.transcribe_one(Path("clip.mp4"), edit_dir, API_KEY)
    assert result == edit_dir / "transcripts" / "clip.json"
    assert capsys.readouterr().out == "cached: clip.json\n"
    assert no_calls(rec)

    rec = install_fakes(transcribe, monkeypatch, tmp_path)
    result = transcribe.transcribe_one(
        Path("clip.mp4"), edit_dir, API_KEY, verbose=False
    )
    assert result == edit_dir / "transcripts" / "clip.json"
    assert capsys.readouterr().out == ""
    assert no_calls(rec)
    assert cached.read_text() == "{}"


@pytest.mark.parametrize("peak, name", [(-20.0, "edit_a"), (-60.0, "edit_b")])
def test_transcribe_one_writes_transcript_json(
    transcribe, tmp_path, monkeypatch, peak, name
):
    edit_dir = tmp_path / name
    payload = {"words": [1, 2], "text": "hi"}
    rec = install_fakes(transcribe, monkeypatch, tmp_path, peak=peak, payload=payload)
    video = Path("dir") / "clip.mp4"

    result = transcribe.transcribe_one(video, edit_dir, API_KEY)

    assert result == edit_dir / "transcripts" / "clip.json"
    assert result.read_text() == json.dumps(payload, indent=2)

    assert rec.count_calls == [video]

    assert len(rec.extract_calls) == 1
    ex_video, dest, track = rec.extract_calls[0]
    assert ex_video == Path("dir") / "clip.mp4"
    assert ex_video != Path("clip.mp4")
    assert dest.name == "clip.wav"
    assert track == 0

    assert rec.peak_calls == [dest]

    assert len(rec.scribe_calls) == 1
    audio, api_key, language, num_speakers = rec.scribe_calls[0]
    assert audio == dest
    assert api_key == API_KEY
    assert language is None
    assert num_speakers is None


def test_transcribe_one_audio_track_and_options_are_passed_through(
    transcribe, tmp_path, monkeypatch
):
    edit_dir = tmp_path / "edit"
    track0 = edit_dir / "transcripts" / "clip.json"
    track0.parent.mkdir(parents=True)
    track0.write_text("SENTINEL-TRACK0-CACHE")

    payload = {"words": [1], "text": "track one"}
    rec = install_fakes(transcribe, monkeypatch, tmp_path, tracks=2, payload=payload)

    result = transcribe.transcribe_one(
        Path("clip.mp4"), edit_dir, API_KEY,
        language="en", num_speakers=2, audio_track=1,
    )

    assert result == edit_dir / "transcripts" / "clip.track1.json"

    assert len(rec.extract_calls) == 1
    _, dest, track = rec.extract_calls[0]
    assert track == 1

    assert len(rec.scribe_calls) == 1
    audio, api_key, language, num_speakers = rec.scribe_calls[0]
    assert audio == dest
    assert api_key == API_KEY
    assert language == "en"
    assert num_speakers == 2

    assert result.read_text() == json.dumps(payload, indent=2)
    assert track0.read_text() == "SENTINEL-TRACK0-CACHE"


@pytest.mark.parametrize(
    "peak, shown, name",
    [
        (-70.0, "-70.0", "edit_a"),
        (float("-inf"), "-inf", "edit_b"),
        (-60.1, "-60.1", "edit_c"),
    ],
)
def test_transcribe_one_silent_single_track_raises_before_upload(
    transcribe, tmp_path, monkeypatch, peak, shown, name
):
    edit_dir = tmp_path / name
    rec = install_fakes(transcribe, monkeypatch, tmp_path, tracks=1, peak=peak)

    with pytest.raises(RuntimeError) as excinfo:
        transcribe.transcribe_one(Path("clip.mp4"), edit_dir, API_KEY)

    assert str(excinfo.value) == (
        f"track 1 of clip.mp4 is silent (peak {shown} dBFS) - not uploading. "
        "Check the source audio."
    )
    assert rec.scribe_calls == []
    assert len(rec.extract_calls) == 1
    assert transcript_files(edit_dir) == []


@pytest.mark.parametrize(
    "tracks, audio_track, expected, name",
    [
        (
            2, 0,
            "track 1 of clip.mp4 is silent (peak -65.0 dBFS) - not uploading. "
            "The file has 2 audio tracks; try --audio-track 1.",
            "edit_a",
        ),
        (
            3, 1,
            "track 2 of clip.mp4 is silent (peak -65.0 dBFS) - not uploading. "
            "The file has 3 audio tracks; try --audio-track 0 or 2.",
            "edit_b",
        ),
        (
            4, 3,
            "track 4 of clip.mp4 is silent (peak -65.0 dBFS) - not uploading. "
            "The file has 4 audio tracks; try --audio-track 0 or 1 or 2.",
            "edit_c",
        ),
    ],
)
def test_transcribe_one_silent_multi_track_lists_other_tracks(
    transcribe, tmp_path, monkeypatch, tracks, audio_track, expected, name
):
    edit_dir = tmp_path / name
    rec = install_fakes(transcribe, monkeypatch, tmp_path, tracks=tracks, peak=-65.0)

    with pytest.raises(RuntimeError) as excinfo:
        transcribe.transcribe_one(
            Path("clip.mp4"), edit_dir, API_KEY, audio_track=audio_track
        )

    assert str(excinfo.value) == expected
    assert rec.scribe_calls == []
    assert transcript_files(edit_dir) == []


def test_transcribe_one_verbose_prints_progress(
    transcribe, tmp_path, monkeypatch, capsys
):
    payload = {"words": ["hi"], "text": "hi"}

    edit_a = tmp_path / "edit_a"
    install_fakes(transcribe, monkeypatch, tmp_path, tracks=2, peak=-20.0, payload=payload)
    capsys.readouterr()
    transcribe.transcribe_one(Path("clip.mp4"), edit_a, API_KEY, audio_track=1)
    lines = capsys.readouterr().out.splitlines()

    assert "  extracting audio from clip.mp4" in lines
    assert (
        "  note: clip.mp4 has 2 audio tracks, using track 2 (--audio-track to change)"
        in lines
    )
    assert any(
        ln.startswith("  uploading clip.wav (") and ln.endswith(" MB)") for ln in lines
    )
    assert any(ln.startswith("  saved: clip.track1.json (") for ln in lines)
    assert "    words: 1" in lines

    edit_b = tmp_path / "edit_b"
    rec = install_fakes(
        transcribe, monkeypatch, tmp_path, tracks=2, peak=-20.0, payload=payload
    )
    capsys.readouterr()
    result = transcribe.transcribe_one(
        Path("clip.mp4"), edit_b, API_KEY, verbose=False, audio_track=1
    )
    out = capsys.readouterr().out

    assert len(rec.extract_calls) == 1
    assert len(rec.scribe_calls) == 1
    assert result == edit_b / "transcripts" / "clip.track1.json"
    assert result.read_text() == json.dumps(payload, indent=2)
    assert out == ""
