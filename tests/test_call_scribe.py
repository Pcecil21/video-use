"""helpers/transcribe.py: call_scribe request fields, options and errors.

Every test here is hermetic. The module is loaded by file path (with a fake
``requests`` module installed first when the real package is missing), then the
module's own ``requests`` attribute is replaced by a recording fake. No network
call can happen. The audio file is synthetic and lives in tmp_path. Nothing here
needs an API key or a .env file; "invented-key" is not a real key.
"""

import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest


MODULE_PATH = Path(__file__).parents[1] / "helpers" / "transcribe.py"
API_KEY = "invented-key"
AUDIO_BYTES = b"invented-audio-bytes"
PAYLOAD = {"text": "invented transcript"}
DEFAULT_DATA = {
    "model_id": "scribe_v1",
    "diarize": "true",
    "tag_audio_events": "true",
    "timestamps_granularity": "word",
}


@pytest.fixture
def transcribe(monkeypatch):
    """Load transcribe.py by path; never touches the network."""
    if importlib.util.find_spec("requests") is None:
        placeholder = types.ModuleType("requests")

        def refuse(*args, **kwargs):
            raise AssertionError("network call attempted")

        placeholder.post = refuse
        monkeypatch.setitem(sys.modules, "requests", placeholder)

    spec = importlib.util.spec_from_file_location(
        "video_use_call_scribe", MODULE_PATH
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # Keep the load from writing helpers/__pycache__ (nothing outside tmp_path).
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    spec.loader.exec_module(module)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    return module


def make_fake_requests(status_code=200, text="", payload=None):
    """A stand-in for the requests module whose post records its calls."""
    calls = []
    uploaded_bytes = []
    handles = []
    json_payload = PAYLOAD if payload is None else payload

    class FakeResponse:
        def __init__(self):
            self.status_code = status_code
            self.text = text

        def json(self):
            return json_payload

    def fake_post(*args, **kwargs):
        calls.append((args, kwargs))
        handle = kwargs["files"]["file"][1]
        handles.append(handle)
        # Read directly, without closing and without a with statement.
        uploaded_bytes.append(handle.read())
        assert handle.closed is False
        return FakeResponse()

    fake = SimpleNamespace(post=fake_post)
    fake.calls = calls
    fake.uploaded_bytes = uploaded_bytes
    fake.handles = handles
    return fake


def install(monkeypatch, transcribe, **kwargs):
    fake_requests = make_fake_requests(**kwargs)
    monkeypatch.setattr(transcribe, "requests", fake_requests)
    # Sanity: the module now posts through the fake.
    assert getattr(transcribe.requests, "post") is getattr(fake_requests, "post")
    return fake_requests


@pytest.fixture
def audio_path(tmp_path):
    path = tmp_path / "clip.wav"
    path.write_bytes(AUDIO_BYTES)
    return path


def test_call_scribe_posts_default_fields(transcribe, audio_path, monkeypatch):
    fake_requests = install(monkeypatch, transcribe)

    result = transcribe.call_scribe(audio_path, API_KEY)

    assert len(fake_requests.calls) == 1
    args, kwargs = fake_requests.calls[0]
    assert args == ("https://api.elevenlabs.io/v1/speech-to-text",)
    assert kwargs["headers"] == {"xi-api-key": "invented-key"}
    assert kwargs["data"] == {
        "model_id": "scribe_v1",
        "diarize": "true",
        "tag_audio_events": "true",
        "timestamps_granularity": "word",
    }
    assert kwargs["timeout"] == 1800

    files = kwargs["files"]
    assert list(files.keys()) == ["file"]
    file_tuple = files["file"]
    assert isinstance(file_tuple, tuple)
    assert len(file_tuple) == 3
    assert file_tuple[0] == audio_path.name
    assert file_tuple[2] == "audio/wav"
    assert "b" in getattr(file_tuple[1], "mode", "")
    assert fake_requests.uploaded_bytes == [AUDIO_BYTES]

    assert result is PAYLOAD
    assert result == {"text": "invented transcript"}


def test_call_scribe_language_and_speakers_are_optional(
    transcribe, audio_path, monkeypatch
):
    cases = [
        ({"language": "en"}, {"language_code": "en"}),
        ({"num_speakers": 2}, {"num_speakers": "2"}),
        (
            {"language": "en", "num_speakers": 2},
            {"language_code": "en", "num_speakers": "2"},
        ),
        ({"language": None, "num_speakers": None}, {}),
        ({"num_speakers": 0}, {}),
    ]
    for options, extra in cases:
        fake_requests = install(monkeypatch, transcribe)
        transcribe.call_scribe(audio_path, API_KEY, **options)
        assert len(fake_requests.calls) == 1, options
        data = fake_requests.calls[0][1]["data"]
        assert data == {**DEFAULT_DATA, **extra}, options
        if "language_code" not in extra:
            assert "language_code" not in data, options
        if "num_speakers" not in extra:
            assert "num_speakers" not in data, options


def test_call_scribe_non_200_raises_runtime_error(
    transcribe, audio_path, monkeypatch
):
    install(monkeypatch, transcribe, status_code=401, text="bad key")
    with pytest.raises(RuntimeError) as excinfo:
        transcribe.call_scribe(audio_path, API_KEY)
    assert str(excinfo.value) == "Scribe returned 401: bad key"

    install(monkeypatch, transcribe, status_code=201, text="unexpected status")
    with pytest.raises(RuntimeError) as excinfo:
        transcribe.call_scribe(audio_path, API_KEY)
    assert str(excinfo.value) == "Scribe returned 201: unexpected status"

    long_text = "A" * 500 + "B" * 100
    assert len(long_text) == 600
    install(monkeypatch, transcribe, status_code=500, text=long_text)
    with pytest.raises(RuntimeError) as excinfo:
        transcribe.call_scribe(audio_path, API_KEY)
    message = str(excinfo.value)
    assert message == "Scribe returned 500: " + "A" * 500
    assert "B" not in message


def test_call_scribe_closes_the_audio_file(transcribe, audio_path, monkeypatch):
    fake_requests = install(monkeypatch, transcribe)

    transcribe.call_scribe(audio_path, API_KEY)

    assert len(fake_requests.handles) == 1
    handle = fake_requests.handles[0]
    assert handle is fake_requests.calls[0][1]["files"]["file"][1]
    assert handle.closed is True
