"""helpers/transcribe.py main(): the command-line wrapper around transcribe_one.

Every test here is hermetic. The module is loaded by file path with a fake
``requests`` installed first, so the real package is not needed and no network
call can happen. load_api_key and transcribe_one are replaced by recorders, so
no key is read, no ffmpeg runs and nothing is uploaded. The only file written
is a one-byte synthetic video inside tmp_path.
"""

import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest


MODULE_PATH = Path(__file__).parents[1] / "helpers" / "transcribe.py"
FAKE_KEY = "test-key-not-real"


@pytest.fixture
def main_env(tmp_path, monkeypatch):
    """Load transcribe.py with a fake requests module and recorder stand-ins."""

    def fake_post(*args, **kwargs):
        raise AssertionError("network call attempted")

    fake_requests = types.ModuleType("requests")
    fake_requests.post = fake_post
    monkeypatch.setitem(sys.modules, "requests", fake_requests)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)

    spec = importlib.util.spec_from_file_location(
        "video_use_transcribe_main", MODULE_PATH
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.requests is fake_requests

    order = []
    one_calls = []

    def fake_load_api_key():
        order.append("key")
        return FAKE_KEY

    def fake_transcribe_one(**kwargs):
        order.append("one")
        one_calls.append(kwargs)
        return kwargs["edit_dir"] / "transcripts" / "x.json"

    monkeypatch.setattr(module, "load_api_key", fake_load_api_key)
    monkeypatch.setattr(module, "transcribe_one", fake_transcribe_one)

    video = tmp_path / "clips" / "talk.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"x")

    def run(*argv):
        monkeypatch.setattr(sys, "argv", ["transcribe.py", *argv])
        return module.main()

    return SimpleNamespace(
        module=module,
        order=order,
        one_calls=one_calls,
        video=video,
        tmp_path=tmp_path,
        run=run,
    )


def test_transcribe_main_video_not_found_exits_before_key_or_upload(
    main_env, monkeypatch
):
    monkeypatch.chdir(main_env.tmp_path)
    missing = main_env.tmp_path / "clips" / "missing.mp4"
    assert not missing.exists()

    with pytest.raises(SystemExit) as exc:
        main_env.run("clips/missing.mp4")

    assert exc.value.code == "video not found: " + str(missing.resolve())
    assert main_env.order == []
    assert main_env.one_calls == []


def test_transcribe_main_defaults(main_env, capsys):
    result = main_env.run(str(main_env.video))

    assert result is None
    assert main_env.order == ["key", "one"]
    assert capsys.readouterr().out == ""

    resolved = main_env.video.resolve()
    assert main_env.one_calls == [
        {
            "video": resolved,
            "edit_dir": resolved.parent / "edit",
            "api_key": FAKE_KEY,
            "language": None,
            "num_speakers": None,
            "audio_track": 0,
        }
    ]


def test_transcribe_main_passes_every_option_through(main_env):
    custom = main_env.tmp_path / "custom-edit"

    main_env.run(
        str(main_env.video),
        "--language",
        "en",
        "--num-speakers",
        "2",
        "--audio-track",
        "3",
        "--edit-dir",
        str(custom),
    )

    assert main_env.order == ["key", "one"]
    assert len(main_env.one_calls) == 1
    call = main_env.one_calls[0]

    assert call["video"] == main_env.video.resolve()
    assert call["api_key"] == FAKE_KEY
    assert call["language"] == "en"
    assert call["num_speakers"] == 2
    assert type(call["num_speakers"]) is int
    assert call["audio_track"] == 3
    assert type(call["audio_track"]) is int
    assert call["edit_dir"] == custom.resolve()


def test_transcribe_main_relative_paths_resolve_against_the_working_directory(
    main_env, monkeypatch
):
    monkeypatch.chdir(main_env.tmp_path)

    main_env.run("clips/../clips/talk.mp4", "--edit-dir", "clips/../out")

    assert main_env.order == ["key", "one"]
    assert len(main_env.one_calls) == 1
    call = main_env.one_calls[0]

    assert call["video"] == main_env.video.resolve()
    assert call["edit_dir"] == (main_env.tmp_path / "out").resolve()
    assert ".." not in call["video"].parts
    assert ".." not in call["edit_dir"].parts
    assert call["video"].is_absolute()
    assert call["edit_dir"].is_absolute()


@pytest.mark.parametrize(
    "extra, message",
    [
        (None, "the following arguments are required: video"),
        (["--num-speakers", "two"], "invalid int value"),
        (["--audio-track", "x"], "invalid int value"),
    ],
)
def test_transcribe_main_rejects_bad_arguments(main_env, capsys, extra, message):
    argv = [] if extra is None else [str(main_env.video), *extra]

    with pytest.raises(SystemExit) as exc:
        main_env.run(*argv)

    assert exc.value.code == 2
    assert message in capsys.readouterr().err
    assert main_env.order == []
    assert main_env.one_calls == []
