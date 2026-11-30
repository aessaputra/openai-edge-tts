import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from tts_handler import _generate_audio


class FakeCommunicate:
    def __init__(self, text, voice, rate):
        self.text = text

    def save_sync(self, path):
        Path(path).write_bytes(b"mp3-bytes")


def test_mp3_returns_generated_file_without_calling_ffmpeg(monkeypatch):
    monkeypatch.setattr("tts_handler.edge_tts.Communicate", FakeCommunicate)

    def unexpected_ffmpeg_check():
        raise AssertionError("ffmpeg must not be checked for mp3")

    monkeypatch.setattr("tts_handler.is_ffmpeg_installed", unexpected_ffmpeg_check)

    path = _generate_audio("hello", "alloy", "mp3", 1.0)

    assert path.endswith(".mp3")
    assert Path(path).read_bytes() == b"mp3-bytes"
    Path(path).unlink()


def test_requested_format_fails_when_ffmpeg_missing(monkeypatch):
    import pytest

    monkeypatch.setattr("tts_handler.edge_tts.Communicate", FakeCommunicate)
    monkeypatch.setattr("tts_handler.is_ffmpeg_installed", lambda: False)

    with pytest.raises(RuntimeError, match="FFmpeg is required for wav output"):
        _generate_audio("hello", "alloy", "wav", 1.0)


def test_wav_conversion_uses_pcm_codec_and_wav_container(monkeypatch):
    monkeypatch.setattr("tts_handler.edge_tts.Communicate", FakeCommunicate)
    monkeypatch.setattr("tts_handler.is_ffmpeg_installed", lambda: True)
    commands = []

    def fake_run(command, **kwargs):
        commands.append(command)
        source = command[command.index("-i") + 1]
        Path(source).unlink(missing_ok=True)
        Path(command[-1]).write_bytes(b"wav-bytes")

    monkeypatch.setattr("tts_handler.subprocess.run", fake_run)

    path = _generate_audio("hello", "alloy", "wav", 1.0)
    command = commands[0]

    assert path.endswith(".wav")
    assert Path(path).read_bytes() == b"wav-bytes"
    assert command[command.index("-c:a") + 1] == "pcm_s16le"
    assert command[command.index("-f") + 1] == "wav"
    Path(path).unlink()
