# server.py

from flask import Flask, request, jsonify, Response
from flask_cors import CORS
from flask_smorest import Api, Blueprint
import marshmallow as ma
from gevent.pywsgi import WSGIServer
from dotenv import load_dotenv
import os
import traceback
import json
import base64
import logging
import concurrent.futures
import queue
import threading
import time

from tts_limits import acquire_generation_slot, release_generation_slot

from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.exceptions import HTTPException

from config import DEFAULT_CONFIGS
from handle_text import prepare_tts_input_with_context
from tts_handler import generate_speech, generate_speech_stream, get_models_formatted, get_models_openai, get_voices, get_voices_formatted, speed_to_rate
from utils import require_api_key, AUDIO_FORMAT_MIME_TYPES

app = Flask(__name__)
load_dotenv()

# Enable only when the app is reachable exclusively through one trusted proxy.
if os.getenv('TRUST_PROXY', 'false').lower() in ('true', '1', 'yes'):
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=0)
app.logger.setLevel(logging.INFO)


@app.after_request
def log_request(response):
    if request.path != '/health' or response.status_code >= 400:
        app.logger.info('%s %s %s %s', request.remote_addr, request.method,
                        request.path, response.status_code)
    return response


API_KEY = os.getenv('API_KEY', DEFAULT_CONFIGS["API_KEY"])
PORT = int(os.getenv('PORT', str(DEFAULT_CONFIGS["PORT"])))

DEFAULT_VOICE = os.getenv('DEFAULT_VOICE', DEFAULT_CONFIGS["DEFAULT_VOICE"])
DEFAULT_RESPONSE_FORMAT = os.getenv('DEFAULT_RESPONSE_FORMAT', DEFAULT_CONFIGS["DEFAULT_RESPONSE_FORMAT"])
DEFAULT_SPEED = float(os.getenv('DEFAULT_SPEED', str(DEFAULT_CONFIGS["DEFAULT_SPEED"])))
MAX_INPUT_CHARS = int(os.getenv('MAX_INPUT_CHARS', '5000'))
MAX_CONTENT_LENGTH = int(os.getenv('MAX_CONTENT_LENGTH', str(1024 * 1024)))
TTS_TIMEOUT_SECONDS = float(os.getenv('TTS_TIMEOUT_SECONDS', '60'))

# CORS: allow all origins so the public deployment works from any browser client.
CORS(app, resources={r"/*": {"origins": "*"}})

# API documentation (flask-smorest / OpenAPI)
app.config.update(
    API_TITLE="OpenAI-compatible Edge TTS API",
    API_VERSION="v1",
    OPENAPI_VERSION="3.0.2",
    OPENAPI_URL_PREFIX="/",
    OPENAPI_SWAGGER_UI_PATH="/",
    OPENAPI_SWAGGER_UI_URL="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.17.14/",
    MAX_CONTENT_LENGTH=MAX_CONTENT_LENGTH,
)
api = Api(app)
api.spec.components.security_scheme(
    "BearerAuth",
    {"type": "http", "scheme": "bearer", "bearerFormat": "API key"},
)


class SpeechRequestSchema(ma.Schema):
    input = ma.fields.String(
        required=True, metadata={"description": "Text to synthesize."}
    )
    model = ma.fields.String(
        metadata={"description": "Accepted for OpenAI client compatibility; currently ignored."}
    )
    voice = ma.fields.String(
        load_default=DEFAULT_VOICE,
        metadata={"description": "Voice ID, for example id-ID-ArdiNeural."},
    )
    response_format = ma.fields.String(
        load_default=DEFAULT_RESPONSE_FORMAT,
        metadata={
            "description": "Audio format: mp3, opus, aac, flac, or wav.",
            "enum": ["mp3", "opus", "aac", "flac", "wav"],
        },
    )
    speed = ma.fields.Float(
        load_default=DEFAULT_SPEED,
        metadata={
            "description": "Playback speed multiplier between 0.25 and 4.0.",
            "minimum": 0.25,
            "maximum": 4.0,
        },
    )
    stream_format = ma.fields.String(
        load_default="audio",
        metadata={
            "description": "Use 'sse' for a text/event-stream response; other values return audio bytes.",
            "enum": ["audio", "sse"],
        },
    )


class VoicesFilterSchema(ma.Schema):
    language = ma.fields.String(metadata={"description": "Locale filter, for example id-ID."})
    locale = ma.fields.String(metadata={"description": "Alias of language."})


class JsonErrorSchema(ma.Schema):
    error = ma.fields.String()


class HealthSchema(ma.Schema):
    status = ma.fields.String()


class ModelSchema(ma.Schema):
    id = ma.fields.String()
    object = ma.fields.String()
    created = ma.fields.Integer()
    owned_by = ma.fields.String()


class ModelNameSchema(ma.Schema):
    id = ma.fields.String()


class ModelsSchema(ma.Schema):
    object = ma.fields.String()
    data = ma.fields.List(ma.fields.Nested(ModelSchema))
    models = ma.fields.List(ma.fields.Nested(ModelNameSchema))


class FormattedVoiceSchema(ma.Schema):
    id = ma.fields.String()
    name = ma.fields.String()


class VoiceSchema(ma.Schema):
    name = ma.fields.String()
    gender = ma.fields.String()
    language = ma.fields.String()


class FormattedVoicesSchema(ma.Schema):
    voices = ma.fields.List(ma.fields.Nested(FormattedVoiceSchema))


class VoicesSchema(ma.Schema):
    voices = ma.fields.List(ma.fields.Nested(VoiceSchema))


api.spec.components.schema("SpeechRequest", schema=SpeechRequestSchema)
api.spec.components.schema("VoicesFilter", schema=VoicesFilterSchema)
api.spec.components.schema("JsonError", schema=JsonErrorSchema)

blp = Blueprint("speech", __name__, description="OpenAI-compatible Edge TTS API")

# DEFAULT_MODEL = os.getenv('DEFAULT_MODEL', 'tts-1')

def _audio_response(audio_data: bytes, mime_type: str, download_name=None):
    headers = {
        'Content-Type': mime_type,
        'Content-Length': str(len(audio_data)),
    }
    if download_name:
        headers['Content-Disposition'] = f'attachment; filename="{download_name}"'
    return Response(audio_data, mimetype=mime_type, headers=headers)


def _read_and_cleanup(path: str) -> bytes:
    try:
        with open(path, 'rb') as audio_file:
            return audio_file.read()
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _cleanup_late_result(completed):
    if completed.cancelled():
        release_generation_slot()
        return
    try:
        os.unlink(completed.result())
    except OSError:
        app.logger.exception("Failed to clean up audio from timed-out TTS generation")
    except Exception:
        app.logger.exception("Timed-out TTS generation failed before returning an audio file")
    finally:
        release_generation_slot()


def _generate_with_timeout(text, voice, response_format, speed):
    if not acquire_generation_slot():
        raise RuntimeError("TTS capacity is full")

    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        future = executor.submit(generate_speech, text, voice, response_format, speed)
    except Exception:
        release_generation_slot()
        executor.shutdown(wait=False)
        raise
    try:
        result = future.result(timeout=TTS_TIMEOUT_SECONDS)
    except concurrent.futures.TimeoutError:
        future.add_done_callback(_cleanup_late_result)
        raise TimeoutError("TTS generation timed out")
    except Exception:
        release_generation_slot()
        raise
    else:
        release_generation_slot()
        return result
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def _stream_with_timeout(text, voice, speed):
    if not acquire_generation_slot():
        raise RuntimeError("TTS capacity is full")

    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    chunks = queue.Queue(maxsize=1)
    finished = object()
    consumer_closed = threading.Event()
    deadline = time.monotonic() + TTS_TIMEOUT_SECONDS
    timeout = TimeoutError("TTS stream timed out")

    def publish(item):
        while not consumer_closed.is_set():
            try:
                chunks.put(item, timeout=min(0.05, max(0, deadline - time.monotonic())))
                return
            except queue.Full:
                if time.monotonic() >= deadline:
                    consumer_closed.set()
                    try:
                        chunks.put_nowait(timeout)
                    except queue.Full:
                        pass
                    return

    def produce():
        try:
            for chunk in generate_speech_stream(text, voice, speed):
                if time.monotonic() >= deadline:
                    consumer_closed.set()
                    return
                publish(chunk)
                if consumer_closed.is_set():
                    return
        except BaseException as error:
            publish(error)
        finally:
            publish(finished)

    try:
        future = executor.submit(produce)
    except Exception:
        release_generation_slot()
        executor.shutdown(wait=False)
        raise
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("TTS stream timed out")
            try:
                item = chunks.get(timeout=remaining)
            except queue.Empty:
                raise TimeoutError("TTS stream timed out")
            if item is finished:
                break
            if isinstance(item, BaseException):
                raise item
            if time.monotonic() >= deadline:
                raise TimeoutError("TTS stream timed out")
            yield item
    finally:
        consumer_closed.set()
        if future.done():
            release_generation_slot()
        else:
            future.add_done_callback(lambda completed: release_generation_slot())
        executor.shutdown(wait=False, cancel_futures=True)


def generate_sse_audio_stream(chunks, voice, speed):
    """Generator function for SSE streaming with JSON events."""
    try:
        # Generate streaming audio chunks and convert to SSE format
        for chunk in chunks:
            # Base64 encode the audio chunk
            encoded_audio = base64.b64encode(chunk).decode('utf-8')
            
            # Create SSE event for audio delta
            event_data = {
                "type": "speech.audio.delta",
                "audio": encoded_audio
            }
            
            # Format as SSE event
            yield f"data: {json.dumps(event_data)}\n\n"
        
        # Send completion event (stream end marker; no usage data, Edge gives none)
        completion_event = {
            "type": "speech.audio.done",
        }
        yield f"data: {json.dumps(completion_event)}\n\n"
        
    except Exception as e:
        app.logger.error(f"Error during SSE streaming: {e!s}")
        # Do not leak internal exception text to streaming clients.
        message = str(e) if isinstance(e, TimeoutError) else "An internal server error occurred"
        error_event = {
            "type": "error",
            "error": message
        }
        yield f"data: {json.dumps(error_event)}\n\n"

# OpenAI endpoint format
@blp.route('/v1/audio/speech', methods=['POST'])
@blp.doc(
    summary="Generate speech audio",
    description=(
        "Returns audio bytes, or a text/event-stream of base64 audio deltas "
        "when stream_format is 'sse'."
    ),
    security=[{"BearerAuth": []}],
    requestBody={
        "required": True,
        "content": {
            "application/json": {
                "schema": {"$ref": "#/components/schemas/SpeechRequest"}
            }
        },
    },
    responses={
        "200": {
            "description": (
                "Audio bytes in the requested format, or text/event-stream when "
                "stream_format is 'sse'."
            ),
            "content": {
                mime: {"schema": {"type": "string", "format": "binary"}}
                for mime in AUDIO_FORMAT_MIME_TYPES.values()
            }
            | {"text/event-stream": {"schema": {"type": "string"}}},
        },
        "400": {
            "description": "Invalid request body or parameters.",
            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/JsonError"}}},
        },
        "401": {
            "description": "Missing or invalid API key.",
            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/JsonError"}}},
        },
        "413": {
            "description": "Request body exceeds MAX_CONTENT_LENGTH.",
            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/JsonError"}}},
        },
        "500": {
            "description": "Internal server error.",
            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/JsonError"}}},
        },
        "504": {
            "description": "TTS generation timed out.",
            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/JsonError"}}},
        },
    },
)
@require_api_key
def text_to_speech():
    try:
        data = request.get_json(silent=True)
        if data is None:
            return jsonify({"error": "Request body must be valid JSON"}), 400
        if 'input' not in data:
            return jsonify({"error": "Missing 'input' in request body"}), 400

        text = data.get('input')
        if not isinstance(text, str):
            return jsonify({"error": "'input' must be a string"}), 400
        if len(text) > MAX_INPUT_CHARS:
            return jsonify({"error": f"'input' must be at most {MAX_INPUT_CHARS} characters"}), 400

        text = prepare_tts_input_with_context(text)

        # model = data.get('model', DEFAULT_MODEL)
        voice = data.get('voice', DEFAULT_VOICE)
        response_format = data.get('response_format', DEFAULT_RESPONSE_FORMAT)
        try:
            speed = float(data.get('speed', DEFAULT_SPEED))
        except (TypeError, ValueError):
            return jsonify({"error": "'speed' must be a number between 0.25 and 4.0"}), 400
        try:
            speed_to_rate(speed)
        except ValueError as e:
            return jsonify({"error": str(e)}), 400

        if response_format not in AUDIO_FORMAT_MIME_TYPES:
            supported = ", ".join(AUDIO_FORMAT_MIME_TYPES)
            return jsonify({"error": f"'response_format' must be one of: {supported}"}), 400

        # Check stream format - only "sse" triggers streaming
        stream_format = data.get('stream_format', 'audio')  # 'audio' (default) or 'sse'
        
        mime_type = AUDIO_FORMAT_MIME_TYPES.get(response_format, "audio/mpeg")
        
        if stream_format == 'sse':
            # Return SSE streaming response with JSON events
            def generate_sse():
                yield from generate_sse_audio_stream(_stream_with_timeout(text, voice, speed), voice, speed)
            
            return Response(
                generate_sse(),
                mimetype='text/event-stream',
                headers={
                    'Content-Type': 'text/event-stream',
                    'Cache-Control': 'no-cache',
                    'Connection': 'keep-alive',
                    'X-Accel-Buffering': 'no'  # Disable nginx buffering
                }
            )
        else:
            # Return raw audio data (like OpenAI) - can be piped to ffplay
            try:
                output_file_path = _generate_with_timeout(text, voice, response_format, speed)
            except TimeoutError:
                return jsonify({"error": "TTS generation timed out"}), 504
            audio_data = _read_and_cleanup(output_file_path)
            return _audio_response(audio_data, mime_type)
            
    except HTTPException:
        raise
    except Exception as e:
        app.logger.error(f"Error in text_to_speech: {e!s}\n{traceback.format_exc()}")
        # Return a 500 error for unhandled exceptions, which is more standard than 400
        return jsonify({"error": "An internal server error occurred"}), 500

# OpenAI endpoint format
@blp.route('/health', methods=['GET'])
@blp.response(200, HealthSchema, description="Service liveness")
def health():
    return jsonify({"status": "ok"})

@blp.route('/v1/models', methods=['GET'])
@blp.route('/v1/audio/models', methods=['GET'])
@blp.response(200, ModelsSchema, description="Available TTS models.")
def list_models():
    payload = get_models_openai()
    # Legacy key kept for existing clients that parse "models".
    payload["models"] = get_models_formatted()
    return jsonify(payload)

# OpenAI endpoint format
@blp.route('/v1/audio/voices', methods=['GET'])
@blp.response(200, FormattedVoicesSchema, description="Voices with friendly IDs.")
def list_voices_formatted():
    return jsonify({"voices": get_voices_formatted()})

@blp.route('/v1/voices', methods=['GET'])
@blp.response(200, VoicesSchema, description="Native Edge TTS voices.")
@blp.doc(
    summary="List native voices",
    description="Optional 'language' or 'locale' query filter.",
    security=[{"BearerAuth": []}],
    parameters=[
        {"name": "language", "in": "query", "required": False,
         "schema": {"type": "string"}, "description": "Locale filter, for example id-ID."},
        {"name": "locale", "in": "query", "required": False,
         "schema": {"type": "string"}, "description": "Alias of language."},
    ],
)
@require_api_key
def list_voices():
    specific_language = None

    if request.method == 'GET':
        data = request.args
    else:
        data = request.get_json(silent=True)
        if data is None:
            return jsonify({"error": "Request body must be valid JSON"}), 400
    if data and ('language' in data or 'locale' in data):
        specific_language = data.get('language') if 'language' in data else data.get('locale')

    return jsonify({"voices": get_voices(specific_language)})

@blp.route('/v1/voices/all', methods=['GET'])
@blp.response(200, VoicesSchema, description="All native Edge TTS voices.")
@blp.doc(
    summary="List all native voices",
    description="Ignores language filters and returns every native voice.",
    security=[{"BearerAuth": []}],
)
@require_api_key
def list_all_voices():
    return jsonify({"voices": get_voices('all')})

api.register_blueprint(blp)

# Alternate aliases stay outside the smorest blueprint so they are not documented.
app.add_url_rule('/audio/speech', endpoint='text_to_speech_alias',
                 view_func=text_to_speech, methods=['POST'])
app.add_url_rule('/models', endpoint='models_alias',
                 view_func=list_models, methods=['GET'])
app.add_url_rule('/audio/models', endpoint='audio_models_alias',
                 view_func=list_models, methods=['GET'])
app.add_url_rule('/audio/voices', endpoint='audio_voices_alias',
                 view_func=list_voices_formatted, methods=['GET'])
app.add_url_rule('/voices', endpoint='voices_alias',
                 view_func=list_voices, methods=['GET'])
app.add_url_rule('/voices/all', endpoint='voices_all_alias',
                 view_func=list_all_voices, methods=['GET'])

print(" Edge TTS (Free Azure TTS) Replacement for OpenAI's TTS API")
print(" ")
print(" * Serving OpenAI Edge TTS")
print(f" * Server running on http://localhost:{PORT}")
print(f" * TTS Endpoint: http://localhost:{PORT}/v1/audio/speech")
print(" ")

if __name__ == '__main__':
    http_server = WSGIServer(('0.0.0.0', PORT), app, log=None)
    http_server.serve_forever()
