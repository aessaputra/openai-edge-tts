import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import pytest
import server


def test_health_returns_service_status():
    response = server.app.test_client().get("/health")

    assert response.status_code == 200
    assert response.json == {"status": "ok"}


def test_speech_requires_api_key(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", True)
    monkeypatch.setattr("utils.API_KEY", "test-key")
    client = server.app.test_client()

    assert client.post("/v1/audio/speech", json={"input": "hello"}).status_code == 401
    response = client.post(
        "/v1/audio/speech",
        json={"input": "hello"},
        headers={"Authorization": "Bearer wrong-key"},
    )
    assert response.status_code == 401


def test_speech_rejects_invalid_json_and_missing_input(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)
    client = server.app.test_client()

    invalid_json = client.post(
        "/v1/audio/speech", data="not-json", content_type="application/json"
    )
    missing_input = client.post("/v1/audio/speech", json={})

    assert invalid_json.status_code == 400
    assert invalid_json.json["error"] == "Request body must be valid JSON"
    assert missing_input.status_code == 400
    assert missing_input.json["error"] == "Missing 'input' in request body"


def test_speech_rejects_invalid_speed(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)
    response = server.app.test_client().post(
        "/v1/audio/speech", json={"input": "hello", "speed": 99}
    )

    assert response.status_code == 400
    assert response.json["error"] == "Speed must be between 0.25 and 4.0 (inclusive)."


@pytest.mark.parametrize("text", ["", "   "])
def test_speech_accepts_empty_text_and_returns_generated_audio(monkeypatch, tmp_path, text):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)
    monkeypatch.setattr(server, "prepare_tts_input_with_context", lambda value: value)
    audio_path = tmp_path / "speech.mp3"
    audio_path.write_bytes(b"audio")
    received = []

    def generate_speech(value, *args):
        received.append(value)
        return str(audio_path)

    monkeypatch.setattr(server, "generate_speech", generate_speech)
    response = server.app.test_client().post("/v1/audio/speech", json={"input": text})

    assert response.status_code == 200
    assert received == [text]


def test_speech_rejects_non_string_input(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)

    response = server.app.test_client().post(
        "/v1/audio/speech", json={"input": 42}
    )

    assert response.status_code == 400
    assert response.json["error"] == "'input' must be a string"


def test_app_enforces_request_size_limit():
    assert server.app.config["MAX_CONTENT_LENGTH"] > 0


def test_speech_rejects_request_body_over_limit(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)
    monkeypatch.setitem(server.app.config, "MAX_CONTENT_LENGTH", 32)

    response = server.app.test_client().post(
        "/v1/audio/speech", data=b'{"input":"' + b"x" * 100 + b'"}',
        content_type="application/json",
    )

    assert response.status_code == 413


def test_speech_rejects_input_over_character_limit(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)
    monkeypatch.setattr(server, "MAX_INPUT_CHARS", 5)

    response = server.app.test_client().post(
        "/v1/audio/speech", json={"input": "123456"}
    )

    assert response.status_code == 400
    assert response.json["error"] == "'input' must be at most 5 characters"


def test_timed_out_generation_cleans_up_late_audio_file(monkeypatch, tmp_path):
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    audio_path = tmp_path / "late.mp3"

    def generate_speech(*args):
        started.set()
        release.wait(timeout=2)
        audio_path.write_bytes(b"late audio")
        finished.set()
        return str(audio_path)

    monkeypatch.setattr(server, "TTS_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(server, "generate_speech", generate_speech)
    monkeypatch.setattr(server, "acquire_generation_slot", lambda: True)
    released = threading.Event()
    monkeypatch.setattr(server, "release_generation_slot", released.set)

    with pytest.raises(TimeoutError, match="TTS generation timed out"):
        server._generate_with_timeout("hello", "voice", "mp3", 1.0)
    assert started.is_set()

    release.set()
    assert finished.wait(timeout=2)
    assert released.wait(timeout=2)
    assert not audio_path.exists()


def test_timed_out_workers_keep_capacity_until_they_stop(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)
    monkeypatch.setattr(server, "TTS_TIMEOUT_SECONDS", 0.02)
    started = threading.Event()
    release = threading.Event()

    def stuck_generation(*args):
        started.set()
        release.wait()
        return "unused.mp3"

    monkeypatch.setattr(server, "generate_speech", stuck_generation)
    reserved_slots = [server.acquire_generation_slot() for _ in range(3)]
    assert all(reserved_slots)
    response = None
    try:
        response = server.app.test_client().post(
            "/v1/audio/speech", json={"input": "hello"}
        )
        assert response.status_code == 504
        assert started.is_set()
        assert server.acquire_generation_slot() is False
    finally:
        release.set()
        if response is not None:
            response.close()
        for _ in reserved_slots:
            server.release_generation_slot()

    deadline = time.monotonic() + 2
    acquired = False
    while not acquired and time.monotonic() < deadline:
        acquired = server.acquire_generation_slot()
        if not acquired:
            time.sleep(0.01)
    assert acquired
    server.release_generation_slot()


def test_sse_stream_times_out_when_upstream_stalls(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)
    monkeypatch.setattr(server, "TTS_TIMEOUT_SECONDS", 0.05)

    def stalled_stream(*args):
        time.sleep(0.3)
        yield b"audio"

    monkeypatch.setattr(server, "generate_speech_stream", stalled_stream)
    response = server.app.test_client().post(
        "/v1/audio/speech", json={"input": "hello", "stream_format": "sse"}
    )
    events = response.get_data(as_text=True)

    assert response.mimetype == "text/event-stream"
    assert '"type": "error"' in events
    assert '"error": "TTS stream timed out"' in events
    assert "speech.audio.done" not in events


def test_sse_timeout_closes_slow_client_stream(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)
    monkeypatch.setattr(server, "TTS_TIMEOUT_SECONDS", 0.05)
    consumed = threading.Event()
    closed = threading.Event()

    def continuous_stream(*args):
        try:
            while True:
                yield b"audio"
        finally:
            closed.set()

    monkeypatch.setattr(server, "generate_speech_stream", continuous_stream)
    response = server.app.test_client().post(
        "/v1/audio/speech", json={"input": "hello", "stream_format": "sse"},
        buffered=False,
    )

    iterator = iter(response.response)
    assert next(iterator).startswith(b"data: ")
    consumed.set()
    time.sleep(0.1)
    response.close()

    assert consumed.is_set()
    assert closed.wait(timeout=1)


def test_sse_timeout_releases_generation_slot_once(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)
    monkeypatch.setattr(server, "TTS_TIMEOUT_SECONDS", 0.05)
    releases = []
    monkeypatch.setattr(server, "acquire_generation_slot", lambda: True)
    monkeypatch.setattr(server, "release_generation_slot", lambda: releases.append(1))

    def stalled_stream(*args):
        time.sleep(0.3)
        yield b"audio"

    monkeypatch.setattr(server, "generate_speech_stream", stalled_stream)
    response = server.app.test_client().post(
        "/v1/audio/speech", json={"input": "hello", "stream_format": "sse"}
    )
    response.get_data()

    deadline = time.monotonic() + 2
    while not releases and time.monotonic() < deadline:
        time.sleep(0.01)
    assert releases == [1]


def test_sse_rejects_input_over_character_limit(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)
    monkeypatch.setattr(server, "MAX_INPUT_CHARS", 5)

    response = server.app.test_client().post(
        "/v1/audio/speech",
        json={"input": "123456", "stream_format": "sse"},
    )

    assert response.status_code == 400
    assert response.json["error"] == "'input' must be at most 5 characters"


@pytest.mark.parametrize("speed", [float("nan"), float("inf"), float("-inf")])
def test_speech_rejects_non_finite_speed(monkeypatch, speed):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)

    response = server.app.test_client().post(
        "/v1/audio/speech", json={"input": "hello", "speed": speed}
    )

    assert response.status_code == 400


def test_speech_rejects_unsupported_response_format(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)

    response = server.app.test_client().post(
        "/v1/audio/speech", json={"input": "hello", "response_format": "xyz"}
    )

    assert response.status_code == 400


def test_speech_rejects_non_numeric_speed(monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)

    response = server.app.test_client().post(
        "/v1/audio/speech", json={"input": "hello", "speed": "fast"}
    )

    assert response.status_code == 400
    assert response.json["error"] == "'speed' must be a number between 0.25 and 4.0"
