"""helpers/transcribe.py with no ElevenLabs API key: it exits with a clear message.

Every test here is hermetic. The module is loaded by file path with a fake
``requests`` installed first, so the real package is not needed and no network
call can happen. Both .env lookups point inside tmp_path, where no .env exists,
and any file read through Path.read_text fails the test.
"""

import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest


MODULE_PATH = Path(__file__).parents[1] / "helpers" / "transcribe.py"
MISSING_KEY_MESSAGE = "ELEVENLABS_API_KEY not found in .env or environment"


@pytest.fixture
def transcribe_env(tmp_path, monkeypatch):
    """Load transcribe.py against a fake requests module and an empty tmp_path."""
    post_calls = []

    def fake_post(*args, **kwargs):
        post_calls.append((args, kwargs))
        raise AssertionError("network call attempted")

    fake_requests = types.ModuleType("requests")
    fake_requests.post = fake_post
    monkeypatch.setitem(sys.modules, "requests", fake_requests)

    spec = importlib.util.spec_from_file_location(
        "video_use_transcribe_missing_key", MODULE_PATH
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.requests is fake_requests

    # The real environment key can never leak in.
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)

    # Both .env lookups (<repo>/.env from __file__, and ./.env) land in tmp_path.
    monkeypatch.setattr(module, "__file__", str(tmp_path / "helpers" / "transcribe.py"))
    monkeypatch.chdir(tmp_path)

    def forbidden_read_text(self, *args, **kwargs):
        raise AssertionError(f"unexpected file read: {self}")

    monkeypatch.setattr(Path, "read_text", forbidden_read_text)

    assert not (tmp_path / ".env").exists()

    return SimpleNamespace(module=module, post_calls=post_calls, tmp_path=tmp_path)


def test_transcribe_missing_key_load_api_key_exits_with_clear_message(transcribe_env):
    with pytest.raises(SystemExit) as exc:
        transcribe_env.module.load_api_key()

    assert exc.value.code == MISSING_KEY_MESSAGE
    assert transcribe_env.post_calls == []
    assert not (transcribe_env.tmp_path / ".env").exists()


def test_transcribe_missing_key_empty_value_counts_as_missing(
    transcribe_env, monkeypatch
):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "")

    with pytest.raises(SystemExit) as exc:
        transcribe_env.module.load_api_key()

    assert exc.value.code == MISSING_KEY_MESSAGE
    assert transcribe_env.post_calls == []
    assert not (transcribe_env.tmp_path / ".env").exists()


def test_transcribe_missing_key_main_exits_before_ffmpeg_or_upload(
    transcribe_env, monkeypatch
):
    module = transcribe_env.module
    tmp_path = transcribe_env.tmp_path

    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"not a real video")

    run_calls = []

    def fake_run(*args, **kwargs):
        run_calls.append((args, kwargs))
        raise AssertionError("subprocess call attempted")

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["transcribe.py", str(clip)])

    with pytest.raises(SystemExit) as exc:
        module.main()

    assert exc.value.code == MISSING_KEY_MESSAGE
    assert run_calls == []
    assert transcribe_env.post_calls == []
    assert not (tmp_path / ".env").exists()
    assert not (tmp_path / "edit").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["clip.mp4"]
