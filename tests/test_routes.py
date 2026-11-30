import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import base64
import json

import pytest
import server


def test_speech_returns_audio_and_cleans_temporary_file(monkeypatch, tmp_path):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)
    audio_path = tmp_path / "speech.mp3"
    audio_path.write_bytes(b"audio-data")
    monkeypatch.setattr(server, "generate_speech", lambda *args: str(audio_path))

    response = server.app.test_client().post(
        "/v1/audio/speech", json={"input": "hello"}
    )

    assert response.status_code == 200
    assert response.mimetype == "audio/mpeg"
    assert response.headers["Content-Length"] == "10"
    assert response.data == b"audio-data"
    assert not audio_path.exists()


def test_speech_uses_default_format_and_speed(monkeypatch, tmp_path):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)
    audio_path = tmp_path / "speech.mp3"
    audio_path.write_bytes(b"mp3")
    monkeypatch.setattr(server, "DEFAULT_RESPONSE_FORMAT", "mp3")
    monkeypatch.setattr(server, "DEFAULT_SPEED", 1.25)
    monkeypatch.setattr(server, "prepare_tts_input_with_context", lambda text: text)
    generated = []

    def generate_speech(*args):
        generated.append(args)
        return str(audio_path)

    monkeypatch.setattr(server, "generate_speech", generate_speech)

    response = server.app.test_client().post(
        "/v1/audio/speech", json={"input": "hello"}
    )

    assert response.status_code == 200
    assert response.mimetype == "audio/mpeg"
    assert generated == [("hello", "id-ID-ArdiNeural", "mp3", 1.25)]


def test_speech_uses_requested_audio_format(monkeypatch, tmp_path):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)
    audio_path = tmp_path / "speech.wav"
    audio_path.write_bytes(b"wav")
    monkeypatch.setattr(server, "prepare_tts_input_with_context", lambda text: text)
    monkeypatch.setattr(server, "generate_speech", lambda *args: str(audio_path))

    response = server.app.test_client().post(
        "/v1/audio/speech",
        json={"input": "hello", "response_format": "wav"},
    )

    assert response.status_code == 200
    assert response.mimetype == "audio/wav"


def test_read_and_cleanup_deletes_file_even_when_read_fails(monkeypatch, tmp_path):
    audio_path = tmp_path / "speech.mp3"
    audio_path.write_bytes(b"audio-data")

    class BrokenFile:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            raise OSError("read failed")

    monkeypatch.setattr("builtins.open", lambda *args, **kwargs: BrokenFile())

    with pytest.raises(OSError, match="read failed"):
        server._read_and_cleanup(str(audio_path))

    assert not audio_path.exists()


def test_speech_returns_500_when_audio_cannot_be_read(monkeypatch, tmp_path):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)
    audio_path = tmp_path / "speech.mp3"
    audio_path.write_bytes(b"audio-data")
    monkeypatch.setattr(server, "generate_speech", lambda *args: str(audio_path))

    def read_failure(path):
        raise OSError("read failed")

    monkeypatch.setattr(server, "_read_and_cleanup", read_failure)
    response = server.app.test_client().post(
        "/v1/audio/speech", json={"input": "hello"}
    )

    assert response.status_code == 500
    assert response.json["error"] == "An internal server error occurred"


def test_speech_returns_500_when_tts_generation_fails(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)
    monkeypatch.setattr(
        server,
        "generate_speech",
        lambda *args: (_ for _ in ()).throw(RuntimeError("tts unavailable")),
    )

    response = server.app.test_client().post(
        "/v1/audio/speech", json={"input": "hello"}
    )

    assert response.status_code == 500
    assert response.json == {
        "error": "An internal server error occurred",
        "details": "tts unavailable",
    }


def test_speech_sse_stream_returns_encoded_audio_events(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)
    monkeypatch.setattr(
        server, "generate_speech_stream", lambda *args: iter([b"audio-chunk"])
    )

    response = server.app.test_client().post(
        "/v1/audio/speech",
        json={"input": "hello", "stream_format": "sse"},
    )
    events = [
        json.loads(line.removeprefix("data: "))
        for line in response.get_data(as_text=True).splitlines()
        if line.startswith("data: ")
    ]

    assert response.mimetype == "text/event-stream"
    assert events == [
        {"type": "speech.audio.delta", "audio": base64.b64encode(b"audio-chunk").decode()},
        {"type": "speech.audio.done"},
    ]


def test_speech_sse_stream_reports_generator_error(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)

    def failed_stream(*args):
        raise RuntimeError("stream unavailable")
        yield b""  # Keep this a generator so the error occurs during iteration.

    monkeypatch.setattr(server, "generate_speech_stream", failed_stream)
    response = server.app.test_client().post(
        "/v1/audio/speech",
        json={"input": "hello", "stream_format": "sse"},
    )
    events = [
        json.loads(line.removeprefix("data: "))
        for line in response.get_data(as_text=True).splitlines()
        if line.startswith("data: ")
    ]

    assert response.mimetype == "text/event-stream"
    assert events == [{"type": "error", "error": "stream unavailable"}]


def test_models_route_returns_openai_and_legacy_shapes():
    response = server.app.test_client().get("/v1/models")

    assert response.status_code == 200
    assert response.json == {
        "object": "list",
        "data": [
            {"id": "tts-1", "object": "model", "created": 0, "owned_by": "openai-edge-tts"},
            {"id": "tts-1-hd", "object": "model", "created": 0, "owned_by": "openai-edge-tts"},
            {"id": "gpt-4o-mini-tts", "object": "model", "created": 0, "owned_by": "openai-edge-tts"},
        ],
        "models": [
            {"id": "tts-1"},
            {"id": "tts-1-hd"},
            {"id": "gpt-4o-mini-tts"},
        ],
    }


def test_protected_voices_route_rejects_missing_key(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", True)

    response = server.app.test_client().get("/v1/voices")

    assert response.status_code == 401


def test_protected_voices_route_accepts_valid_key(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", True)
    monkeypatch.setattr("utils.API_KEY", "test-key")
    monkeypatch.setattr(server, "get_voices", lambda language: [{"language": language}])

    response = server.app.test_client().get(
        "/v1/voices?language=id-ID",
        headers={"Authorization": "Bearer test-key"},
    )

    assert response.status_code == 200
    assert response.json == {"voices": [{"language": "id-ID"}]}


def test_voices_route_accepts_locale_in_post_body(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)
    monkeypatch.setattr(server, "get_voices", lambda language: [{"language": language}])

    response = server.app.test_client().post("/v1/voices", json={"locale": "en-US"})

    assert response.status_code == 200
    assert response.json == {"voices": [{"language": "en-US"}]}


def test_all_voices_route_returns_unfiltered_voices(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)
    monkeypatch.setattr(server, "get_voices", lambda language: [{"language": language}])

    response = server.app.test_client().get("/v1/voices/all")

    assert response.status_code == 200
    assert response.json == {"voices": [{"language": "all"}]}
