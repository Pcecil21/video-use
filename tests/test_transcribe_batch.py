"""helpers/transcribe_batch.py: video discovery, exits, cache skip and pass-through.

Every test here is hermetic. transcribe_batch.py imports load_api_key,
transcribe_one and transcript_path from a module named ``transcribe`` at import
time, so a fake ``transcribe`` module is installed in sys.modules first and the
real helpers/transcribe.py (which imports requests and may look at .env) is
never imported. No network, no ffmpeg, no real API key; all values are invented.
"""

import importlib.util
import re
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest


MODULE_PATH = Path(__file__).parents[1] / "helpers" / "transcribe_batch.py"
FAKE_API_KEY = "test-key-not-real"
ARROW = "→"
DONE_IN_RE = re.compile(r"^done in [0-9]+\.[0-9]s$")


@pytest.fixture
def batch_env(monkeypatch):
    """Load transcribe_batch.py against a fake transcribe module."""
    # The real environment key can never leak in.
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)

    key_calls = []
    transcribe_calls = []

    def fake_load_api_key():
        key_calls.append(1)
        return FAKE_API_KEY

    def fake_transcript_path(edit_dir, video, audio_track=0):
        if audio_track == 0:
            return edit_dir / "transcripts" / f"{video.stem}.json"
        return edit_dir / "transcripts" / f"{video.stem}.track{audio_track}.json"

    def fake_transcribe_one(**kwargs):
        transcribe_calls.append(kwargs)
        video = kwargs["video"]
        if video.stem == "bad":
            raise RuntimeError("scribe failed")
        return kwargs["edit_dir"] / "transcripts" / f"{video.stem}.json"

    fake_transcribe = types.ModuleType("transcribe")
    fake_transcribe.load_api_key = fake_load_api_key
    fake_transcribe.transcribe_one = fake_transcribe_one
    fake_transcribe.transcript_path = fake_transcript_path
    monkeypatch.setitem(sys.modules, "transcribe", fake_transcribe)

    spec = importlib.util.spec_from_file_location(
        "video_use_transcribe_batch", MODULE_PATH
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.load_api_key is fake_load_api_key
    assert module.transcribe_one is fake_transcribe_one
    assert module.transcript_path is fake_transcript_path

    return SimpleNamespace(
        module=module,
        key_calls=key_calls,
        transcribe_calls=transcribe_calls,
    )


def _make_videos_dir(tmp_path, *names):
    videos = tmp_path / "videos"
    videos.mkdir()
    for name in names:
        (videos / name).write_bytes(b"not a real video")
    return videos


def _write_cache(videos, name, edit_dir=None):
    transcripts = (edit_dir or (videos / "edit")) / "transcripts"
    transcripts.mkdir(parents=True)
    (transcripts / name).write_text("{}", encoding="utf-8")


def test_transcribe_batch_finds_only_listed_extensions(batch_env, tmp_path):
    module = batch_env.module
    assert module.VIDEO_EXTS == {
        ".mp4", ".MP4", ".mov", ".MOV", ".mkv", ".MKV", ".avi", ".AVI", ".m4v",
    }

    folder = tmp_path / "folder"
    folder.mkdir()
    for name in (
        "clip1.mp4",
        "clip2.mov",
        "clip3.MKV",
        "clip4.AVI",
        "clip5.m4v",
        "notes.txt",
        "skip.webm",
    ):
        (folder / name).write_bytes(b"not a real video")
    nested = folder / "nested"
    nested.mkdir()
    (nested / "inside.mp4").write_bytes(b"not a real video")
    (folder / "folder.mp4").mkdir()

    found = module.find_videos(folder)

    assert [p.name for p in found] == [
        "clip1.mp4",
        "clip2.mov",
        "clip3.MKV",
        "clip4.AVI",
        "clip5.m4v",
    ]
    assert len(found) == 5
    assert found == sorted(found)
    assert all(p.parent == folder for p in found)

    names = {p.name for p in found}
    assert "notes.txt" not in names
    assert "skip.webm" not in names
    assert "inside.mp4" not in names
    assert "folder.mp4" not in names


def test_transcribe_batch_rejects_non_directory(batch_env, tmp_path, monkeypatch):
    module = batch_env.module

    missing = tmp_path / "missing"
    monkeypatch.setattr(sys, "argv", ["transcribe_batch.py", str(missing)])
    with pytest.raises(SystemExit) as exc:
        module.main()
    assert exc.value.code == "not a directory: " + str(missing.resolve())

    regular = tmp_path / "plain.mp4"
    regular.write_bytes(b"not a real video")
    monkeypatch.setattr(sys, "argv", ["transcribe_batch.py", str(regular)])
    with pytest.raises(SystemExit) as exc:
        module.main()
    assert exc.value.code == "not a directory: " + str(regular.resolve())

    assert batch_env.key_calls == []
    assert batch_env.transcribe_calls == []


def test_transcribe_batch_no_videos_exits_after_creating_transcripts_dir(
    batch_env, tmp_path, monkeypatch
):
    videos = _make_videos_dir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["transcribe_batch.py", str(videos)])

    with pytest.raises(SystemExit) as exc:
        batch_env.module.main()

    assert exc.value.code == "no videos found in " + str(videos.resolve())
    assert (videos / "edit" / "transcripts").is_dir()
    assert batch_env.key_calls == []
    assert batch_env.transcribe_calls == []


def test_transcribe_batch_all_cached_returns_without_loading_key(
    batch_env, tmp_path, monkeypatch, capsys
):
    videos = _make_videos_dir(tmp_path, "only.mp4")
    _write_cache(videos, "only.json")
    monkeypatch.setattr(sys, "argv", ["transcribe_batch.py", str(videos)])

    batch_env.module.main()

    lines = capsys.readouterr().out.splitlines()
    assert "found 1 videos (1 cached, 0 to transcribe)" in lines
    assert "nothing to do" in lines
    assert batch_env.key_calls == []
    assert batch_env.transcribe_calls == []


def test_transcribe_batch_pending_passes_options_and_prints_success(
    batch_env, tmp_path, monkeypatch, capsys
):
    videos = _make_videos_dir(tmp_path, "talk.mp4")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "transcribe_batch.py",
            str(videos),
            "--language",
            "en",
            "--num-speakers",
            "2",
            "--workers",
            "3",
        ],
    )

    batch_env.module.main()

    assert len(batch_env.key_calls) == 1
    assert batch_env.transcribe_calls == [
        {
            "video": (videos / "talk.mp4").resolve(),
            "edit_dir": (videos / "edit").resolve(),
            "api_key": FAKE_API_KEY,
            "language": "en",
            "num_speakers": 2,
            "verbose": False,
            "audio_track": 0,
        }
    ]
    call = batch_env.transcribe_calls[0]
    assert type(call["num_speakers"]) is int
    assert call["verbose"] is False
    assert type(call["audio_track"]) is int
    assert (videos / "edit" / "transcripts").is_dir()

    lines = capsys.readouterr().out.splitlines()
    assert "found 1 videos (0 cached, 1 to transcribe)" in lines
    assert "transcribing 1 files with 3 parallel workers" in lines
    # One success line with the stated prefix through talk.json; trailing text
    # after talk.json is not pinned.
    success_prefix = f"  + talk  {ARROW}  talk.json"
    success = [line for line in lines if line.startswith("  + ")]
    assert len(success) == 1
    assert success[0].startswith(success_prefix)
    assert any(DONE_IN_RE.match(line) for line in lines)


def test_transcribe_batch_failure_exits_1_with_summary(
    batch_env, tmp_path, monkeypatch, capsys
):
    videos = _make_videos_dir(tmp_path, "bad.mp4")
    monkeypatch.setattr(sys, "argv", ["transcribe_batch.py", str(videos)])

    with pytest.raises(SystemExit) as exc:
        batch_env.module.main()

    assert exc.value.code == 1
    assert type(exc.value.code) is int
    assert len(batch_env.key_calls) == 1
    assert len(batch_env.transcribe_calls) == 1

    lines = capsys.readouterr().out.splitlines()
    assert "found 1 videos (0 cached, 1 to transcribe)" in lines
    assert "transcribing 1 files with 4 parallel workers" in lines
    assert "  x bad  FAILED: scribe failed" in lines
    assert any(DONE_IN_RE.match(line) for line in lines)
    assert "1 failures:" in lines
    assert "  bad.mp4: scribe failed" in lines


def test_transcribe_batch_custom_edit_dir_and_audio_track_cache(
    batch_env, tmp_path, monkeypatch, capsys
):
    videos = _make_videos_dir(tmp_path, "mic.mp4")
    _write_cache(videos, "mic.json")  # a track-0 cache file in the default tree
    other_edit = tmp_path / "other-edit"
    # The same track-0 cache file inside the custom edit dir: a cache lookup
    # that ignored --audio-track would find it here and wrongly skip the video.
    _write_cache(videos, "mic.json", edit_dir=other_edit)
    assert not (other_edit / "transcripts" / "mic.track1.json").exists()
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "transcribe_batch.py",
            str(videos),
            "--audio-track",
            "1",
            "--edit-dir",
            str(other_edit),
        ],
    )

    batch_env.module.main()

    assert len(batch_env.transcribe_calls) == 1
    call = batch_env.transcribe_calls[0]
    assert call["edit_dir"] == other_edit.resolve()
    assert call["edit_dir"] != (videos / "edit").resolve()
    assert call["audio_track"] == 1
    assert type(call["audio_track"]) is int
    assert call["video"] == (videos / "mic.mp4").resolve()
    assert (other_edit / "transcripts").is_dir()

    lines = capsys.readouterr().out.splitlines()
    assert "found 1 videos (0 cached, 1 to transcribe)" in lines
