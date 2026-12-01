import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import server


@pytest.fixture()
def client():
    return server.app.test_client()


def test_openapi_spec_lists_canonical_routes_only(client):
    paths = client.get("/openapi.json").get_json()["paths"]
    for path, methods in paths.items():
        if path in {"/v1/models", "/v1/audio/models", "/v1/audio/voices", "/v1/voices", "/v1/voices/all"}:
            assert set(methods) == {"get"}

    assert "/health" in paths
    assert "/v1/audio/speech" in paths
    assert "/v1/models" in paths
    assert "/v1/audio/models" in paths
    assert "/v1/audio/voices" in paths
    assert "/v1/voices" in paths
    assert "/v1/voices/all" in paths
    for alias in (
        "/audio/speech",
        "/models",
        "/audio/voices",
        "/voices",
        "/voices/all",
    ):
        assert alias not in paths


def test_swagger_ui_is_served_at_domain_root(client):
    response = client.get("/")

    assert response.status_code == 200
    assert b"swagger" in response.data.lower()


def test_health_endpoint_is_documented(client):
    operation = client.get("/openapi.json").get_json()["paths"]["/health"]["get"]

    schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
    assert schema["$ref"].endswith("/Health")

    response = client.get("/health").get_json()
    assert response == {"status": "ok"}


def test_speech_documents_audio_and_sse_responses(client):
    operation = client.get("/openapi.json").get_json()["paths"]["/v1/audio/speech"]["post"]

    content = operation["responses"]["200"]["content"]
    assert content["audio/mpeg"]["schema"]["format"] == "binary"
    assert "text/event-stream" in content


def test_speech_request_schema_matches_supported_fields(client):
    schemas = client.get("/openapi.json").get_json()["components"]["schemas"]
    speech = schemas["SpeechRequest"]

    assert "input" in speech["required"]
    assert set(speech["properties"]) == {
        "input", "model", "voice", "response_format", "speed", "stream_format"
    }
    assert speech["properties"]["response_format"]["enum"] == [
        "mp3", "opus", "aac", "flac", "wav"
    ]
    assert speech["properties"]["speed"]["minimum"] == 0.25
    assert speech["properties"]["speed"]["maximum"] == 4.0
    assert speech["properties"]["stream_format"]["enum"] == ["audio", "sse"]


def test_protected_endpoints_document_bearer_auth(client):
    paths = client.get("/openapi.json").get_json()["paths"]

    assert paths["/v1/audio/speech"]["post"]["security"] == [{"BearerAuth": []}]
    assert paths["/v1/voices"]["get"]["security"] == [{"BearerAuth": []}]
    assert paths["/v1/voices/all"]["get"]["security"] == [{"BearerAuth": []}]
    assert "security" not in paths["/health"]["get"]


def test_voices_get_documents_language_and_locale_query_params(client):
    params = client.get("/openapi.json").get_json()["paths"]["/v1/voices"]["get"]["parameters"]

    names = {p["name"]: p["in"] for p in params}
    assert names.get("language") == "query"
    assert names.get("locale") == "query"


def test_speech_documents_413_and_json_error_body(client):
    operation = client.get("/openapi.json").get_json()["paths"]["/v1/audio/speech"]["post"]

    assert "413" in operation["responses"]
    error_schema = operation["responses"]["400"]["content"]["application/json"]["schema"]
    assert error_schema["$ref"].endswith("/JsonError")

    schemas = client.get("/openapi.json").get_json()["components"]["schemas"]
    assert schemas["JsonError"]["properties"] == {"error": {"type": "string"}}


def test_legacy_aliases_still_work(client, monkeypatch):
    monkeypatch.setattr("utils.REQUIRE_API_KEY", False)

    assert client.get("/models").status_code == 200
    assert client.get("/audio/voices").status_code == 200
