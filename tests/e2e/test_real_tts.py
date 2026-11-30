import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

from tts_handler import generate_speech

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        os.getenv("RUN_E2E_TTS") != "1",
        reason="set RUN_E2E_TTS=1 to call the real Edge TTS service",
    ),
]


def test_real_edge_tts_generates_and_converts_audio(tmp_path):
    mp3_path = generate_speech("hello from the end to end test", "alloy", "mp3", 1.0)
    try:
        assert Path(mp3_path).stat().st_size > 0
    finally:
        Path(mp3_path).unlink(missing_ok=True)

    wav_path = generate_speech("hello from the end to end test", "alloy", "wav", 1.0)
    try:
        assert Path(wav_path).suffix == ".wav"
        assert Path(wav_path).stat().st_size > 0
    finally:
        Path(wav_path).unlink(missing_ok=True)
