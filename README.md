# OpenAI-Compatible Edge-TTS API

A self-hosted text-to-speech API that emulates OpenAI's `/v1/audio/speech` endpoint using Microsoft Edge's online TTS service through [`edge-tts`](https://github.com/rany2/edge-tts). It supports OpenAI-style requests, native Edge voices, multiple audio formats, and Server-Sent Events streaming.

## Features

- OpenAI-compatible `POST /v1/audio/speech`
- Raw audio or SSE streaming (`stream_format: "sse"`)
- OpenAI voice aliases and direct `edge-tts` voice IDs
- Output formats: `mp3`, `opus`, `aac`, `flac`, `wav`
- Bearer API-key authentication (optional)
- OpenAPI 3.0 spec at `/openapi.json` and Swagger UI at `/`
- Structured JSON errors
- Bounded concurrency and request timeouts

## Quick Start

Run with Docker Compose:

```bash
cp .env.example .env
docker compose up --build
```

The service listens on `http://localhost:5050`.

Generate speech:

```bash
curl -X POST http://localhost:5050/v1/audio/speech \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer your_api_key_here" \
  -d '{
    "input": "Hello from Edge TTS.",
    "voice": "id-ID-ArdiNeural",
    "response_format": "mp3"
  }' \
  --output speech.mp3
```

> [!NOTE]
> Non-MP3 output requires `ffmpeg`. Build the image with `INSTALL_FFMPEG_ARG=true` or install `ffmpeg` on the host.

## Configuration

Configuration is read from environment variables or a `.env` file.

| Variable | Default | Description |
| --- | --- | --- |
| `API_KEY` | `your_api_key_here` | Bearer token accepted by protected endpoints |
| `REQUIRE_API_KEY` | `True` | Set to `False` to disable authentication |
| `PORT` | `5050` | Listening port |
| `DEFAULT_VOICE` | `id-ID-ArdiNeural` | Voice used when the request omits `voice` |
| `DEFAULT_RESPONSE_FORMAT` | `mp3` | Audio format used when the request omits `response_format` |
| `DEFAULT_SPEED` | `1.0` | Playback speed used when the request omits `speed` |
| `DEFAULT_LANGUAGE` | `id-ID` | Fallback locale for `/v1/voices` |
| `MAX_INPUT_CHARS` | `5000` | Maximum accepted input length |
| `MAX_CONTENT_LENGTH` | `1048576` | Maximum request body size in bytes |
| `TTS_TIMEOUT_SECONDS` | `60` | Per-request generation timeout |
| `FFMPEG_TIMEOUT_SECONDS` | `60` | Timeout for non-MP3 audio conversion |
| `TRUST_PROXY` | `False` | Trust one upstream proxy for client IP and scheme |

`.env.example`:

```env
API_KEY=your_api_key_here
PORT=5050
DEFAULT_VOICE=id-ID-ArdiNeural
DEFAULT_RESPONSE_FORMAT=mp3
DEFAULT_SPEED=1.0
DEFAULT_LANGUAGE=id-ID
REQUIRE_API_KEY=True
TRUST_PROXY=False
```

## API

Interactive documentation is available at `/`; the machine-readable spec is at `/openapi.json`.

### Endpoints

| Method | Path | Auth | Description |
| --- | --- | --- | --- |
| `POST` | `/v1/audio/speech` | Yes | Generate speech |
| `GET/POST` | `/v1/models` | No | List models |
| `GET/POST` | `/v1/audio/models` | No | Alias of `/v1/models` |
| `GET/POST` | `/v1/audio/voices` | No | OpenAI-style voice IDs |
| `GET/POST` | `/v1/voices` | Yes | Native Edge voices, optional locale filter |
| `GET/POST` | `/v1/voices/all` | Yes | All native Edge voices |
| `GET` | `/health` | No | Liveness check |
| `GET` | `/` | No | Swagger UI |
| `GET` | `/openapi.json` | No | OpenAPI specification |

Alternate aliases remain available for existing clients and are not listed in the OpenAPI spec: `/audio/speech`, `/models`, `/audio/models`, `/audio/voices`, `/voices`, `/voices/all`.

### Authentication

Protected endpoints expect:

```http
Authorization: Bearer your_api_key_here
```

Missing or invalid credentials return `401`.

### Speech Request

`POST /v1/audio/speech` accepts JSON:

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `input` | string | Yes | Text to synthesize |
| `model` | string | No | Accepted for client compatibility; ignored |
| `voice` | string | No | Voice ID such as `id-ID-ArdiNeural` |
| `response_format` | string | No | `mp3`, `opus`, `aac`, `flac`, or `wav` |
| `speed` | number | No | Playback multiplier, `0.25` to `4.0` |
| `stream_format` | string | No | `audio` (default) or `sse` |

### SSE Streaming

Set `stream_format` to `sse` to receive `text/event-stream`:

```
data: {"type": "speech.audio.delta", "audio": "base64-encoded-audio-chunk"}

data: {"type": "speech.audio.done"}
```

Streaming errors are reported as:

```
data: {"type": "error", "error": "..."}
```

### Voices

- `GET/POST /v1/voices` accepts an optional `language` or `locale` query parameter, or a JSON body with either key.
- `GET/POST /v1/voices/all` ignores filters and returns every voice.
- `GET/POST /v1/audio/voices` returns OpenAI-style IDs mapped to voice names.

### Health

```bash
curl http://localhost:5050/health
```

```json
{"status": "ok"}
```

### Errors

Errors return a JSON body:

```json
{"error": "Missing 'input' in request body"}
```

| Status | Meaning |
| --- | --- |
| `400` | Invalid request body or parameters |
| `401` | Missing or invalid API key |
| `500` | Internal error |
| `504` | Generation timed out |

## Development

Install dependencies and run the server locally:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app/server.py
```

Run the test suite and linter:

```bash
pip install pytest ruff
pytest -q
ruff check app/ tests/
```

End-to-end tests call the real Edge TTS service and FFmpeg. They are skipped unless enabled:

```bash
RUN_E2E_TTS=1 pytest -m e2e
```

## Deployment Notes

- The container runs as a non-root user and exposes port `5050`.
- `docker-compose.coolify.yml` is provided for Coolify deployments.
- Set `TRUST_PROXY=True` only when the app is behind exactly one trusted reverse proxy.
- Non-MP3 formats need `ffmpeg` in the image.

## Integrations

This API works with tools that accept a custom OpenAI-compatible TTS base URL:

- **Open WebUI**: Settings → Audio → OpenAI TTS. Use `http://host.docker.internal:5050/v1` when both run in Docker.
- **AnythingLLM**: Settings → Voice & Speech → Generic OpenAI TTS provider.

> [!IMPORTANT]
> Keep the API key out of client-side code. Route browser or mobile traffic through your own backend.
