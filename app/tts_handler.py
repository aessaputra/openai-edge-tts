# tts_handler.py

import asyncio
import concurrent.futures
import inspect
import math

import edge_tts
import tempfile
import subprocess
import os
from pathlib import Path

from config import DEFAULT_CONFIGS

# Language default (environment variable)
DEFAULT_LANGUAGE = os.getenv('DEFAULT_LANGUAGE', DEFAULT_CONFIGS["DEFAULT_LANGUAGE"])
FFMPEG_TIMEOUT_SECONDS = float(os.getenv('FFMPEG_TIMEOUT_SECONDS', '60'))

# OpenAI voice names mapped to edge-tts equivalents
voice_mapping = {
    'alloy': 'en-US-JennyNeural',
    'ash': 'en-US-AndrewNeural',
    'ballad': 'en-GB-ThomasNeural',
    'coral': 'en-AU-NatashaNeural',
    'echo': 'en-US-GuyNeural',
    'fable': 'en-GB-SoniaNeural',
    'nova': 'en-US-AriaNeural',
    'onyx': 'en-US-EricNeural',
    'sage': 'en-US-JennyNeural',
    'shimmer': 'en-US-EmmaNeural',
    'verse': 'en-US-BrianNeural',
}

model_data = [
        {"id": "tts-1", "name": "Text-to-speech v1"},
        {"id": "tts-1-hd", "name": "Text-to-speech v1 HD"},
        {"id": "gpt-4o-mini-tts", "name": "GPT-4o mini TTS"}
    ]

def is_ffmpeg_installed():
    """Check if FFmpeg is installed and accessible."""
    try:
        subprocess.run(['ffmpeg', '-version'], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return True
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False

def generate_speech_stream(text: str, voice: str, speed=1.0):
    """Generate streaming speech audio."""
    # Determine if the voice is an OpenAI-compatible voice or a direct edge-tts voice
    edge_tts_voice = voice_mapping.get(voice, voice)

    # Convert speed to SSML rate format
    try:
        speed_rate = speed_to_rate(speed)
    except Exception as e:
        print(f"Error converting speed: {e}. Defaulting to +0%.")
        speed_rate = "+0%"

    communicator = edge_tts.Communicate(text=text, voice=edge_tts_voice, rate=speed_rate)

    for chunk in communicator.stream_sync():
        if chunk.get("type") == "audio" and chunk.get("data") is not None:
            yield chunk["data"]

def _run_coro_sync(coro):
    """Run a coroutine to completion from sync code without reusing a loop."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(asyncio.run, coro).result()


def _generate_audio(text, voice, response_format, speed):
    """Generate TTS audio and optionally convert to a different format."""
    # Determine if the voice is an OpenAI-compatible voice or a direct edge-tts voice
    edge_tts_voice = voice_mapping.get(voice, voice)  # Use mapping if in OpenAI names, otherwise use as-is

    # Generate the TTS output in mp3 format first
    temp_mp3_file_obj = tempfile.NamedTemporaryFile(delete=False, suffix=".mp3")
    temp_mp3_path = temp_mp3_file_obj.name

    # Convert speed to SSML rate format
    try:
        speed_rate = speed_to_rate(speed)  # Convert speed value to "+X%" or "-X%"
    except Exception as e:
        print(f"Error converting speed: {e}. Defaulting to +0%.")
        speed_rate = "+0%"

    # Generate the MP3 file
    try:
        communicator = edge_tts.Communicate(text=text, voice=edge_tts_voice, rate=speed_rate)
        communicator.save_sync(temp_mp3_path)
    except Exception:
        temp_mp3_file_obj.close()
        Path(temp_mp3_path).unlink(missing_ok=True)
        raise
    temp_mp3_file_obj.close() # Explicitly close our file object for the initial mp3

    # If the requested format is mp3, return the generated file directly
    if response_format == "mp3":
        return temp_mp3_path

    # Check if FFmpeg is installed
    try:
        ffmpeg_installed = is_ffmpeg_installed()
    except Exception:
        temp_mp3_file_obj.close()
        Path(temp_mp3_path).unlink(missing_ok=True)
        raise
    if not ffmpeg_installed:
        Path(temp_mp3_path).unlink(missing_ok=True)
        raise RuntimeError(f"FFmpeg is required for {response_format} output")

    # Create a new temporary file for the converted output
    try:
        converted_file_obj = tempfile.NamedTemporaryFile(delete=False, suffix=f".{response_format}")
    except Exception:
        Path(temp_mp3_path).unlink(missing_ok=True)
        raise
    converted_path = converted_file_obj.name
    converted_file_obj.close() # Close file object, ffmpeg will write to the path

    # Build the FFmpeg command
    ffmpeg_command = [
        "ffmpeg",
        "-i", temp_mp3_path,  # Input file path
        "-c:a", {
            "aac": "aac",
            "mp3": "libmp3lame",
            "wav": "pcm_s16le",
            "opus": "libopus",
            "flac": "flac"
        }.get(response_format, "aac"),  # Default to AAC if unknown
    ]

    if response_format != "wav":
        ffmpeg_command.extend(["-b:a", "192k"])

    ffmpeg_command.extend([
        "-f", {
            "aac": "mp4",  # AAC in MP4 container
            "mp3": "mp3",
            "wav": "wav",
            "opus": "ogg",
            "flac": "flac"
        }.get(response_format, response_format),  # Default to matching format
        "-y",  # Overwrite without prompt
        converted_path  # Output file path
    ])

    try:
        # Run FFmpeg command and ensure no errors occur
        subprocess.run(ffmpeg_command, check=True, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=FFMPEG_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        Path(converted_path).unlink(missing_ok=True)
        Path(temp_mp3_path).unlink(missing_ok=True)
        raise RuntimeError("FFmpeg conversion timed out")
    except subprocess.CalledProcessError as e:
        error_message = f"FFmpeg error during audio conversion. Command: '{' '.join(e.cmd)}'. Stderr: {e.stderr.decode('utf-8', 'ignore')}"
        print(error_message) # Log for server-side diagnosis
        Path(converted_path).unlink(missing_ok=True)
        Path(temp_mp3_path).unlink(missing_ok=True)
        raise RuntimeError(f"FFmpeg error during audio conversion: {e}") # The raised error will still have details via e
    except Exception:
        Path(converted_path).unlink(missing_ok=True)
        Path(temp_mp3_path).unlink(missing_ok=True)
        raise

    # Clean up the original temporary file (original mp3) as it's now converted
    Path(temp_mp3_path).unlink(missing_ok=True)

    return converted_path

def generate_speech(text, voice, response_format, speed=1.0):
    return _generate_audio(text, voice, response_format, speed)

def get_models_formatted():
    return [{ "id": x["id"] } for x in model_data]

def get_models_openai():
    """OpenAI-compatible list shape: {object: list, data: [Model]}."""
    return {
        "object": "list",
        "data": [
            {
                "id": x["id"],
                "object": "model",
                "created": 0,
                "owned_by": "openai-edge-tts",
            }
            for x in model_data
        ],
    }

def get_voices_formatted():
    return [{ "id": k, "name": v } for k, v in voice_mapping.items()]

def _get_voices(language=None):
    # List all voices, filter by language if specified
    all_voices = edge_tts.list_voices()
    if inspect.isawaitable(all_voices):
        all_voices = _run_coro_sync(all_voices)
    language = language or DEFAULT_LANGUAGE  # Use default if no language specified
    filtered_voices = [
        {"name": v['ShortName'], "gender": v['Gender'], "language": v['Locale']}
        for v in all_voices if language == 'all' or language is None or v['Locale'] == language
    ]
    return filtered_voices

def get_voices(language=None):
    return _get_voices(language)

def speed_to_rate(speed: float) -> str:
    """
    Converts a multiplicative speed value to the edge-tts "rate" format.
    
    Args:
        speed (float): The multiplicative speed value (e.g., 1.5 for +50%, 0.5 for -50%).
    
    Returns:
        str: The formatted "rate" string (e.g., "+50%" or "-50%").
    """
    if not math.isfinite(speed) or speed < 0.25 or speed > 4.0:
        raise ValueError("Speed must be between 0.25 and 4.0 (inclusive).")

    # Convert speed to percentage change
    percentage_change = (speed - 1) * 100

    # Format with a leading "+" or "-" as required
    return f"{percentage_change:+.0f}%"
