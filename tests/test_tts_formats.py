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


def test_ffmpeg_conversion_has_a_timeout(monkeypatch):
    import pytest
    import tts_handler

    monkeypatch.setattr("tts_handler.edge_tts.Communicate", FakeCommunicate)
    monkeypatch.setattr("tts_handler.is_ffmpeg_installed", lambda: True)
    calls = []

    def timed_out_run(command, **kwargs):
        calls.append(kwargs)
        raise tts_handler.subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr("tts_handler.subprocess.run", timed_out_run)

    with pytest.raises(RuntimeError, match="FFmpeg conversion timed out"):
        _generate_audio("hello", "alloy", "wav", 1.0)

    assert calls[0]["timeout"] > 0


def test_mp3_temp_file_is_removed_when_ffmpeg_check_fails(monkeypatch):
    import pytest
    import tts_handler

    monkeypatch.setattr("tts_handler.edge_tts.Communicate", FakeCommunicate)
    temp_paths = []
    real_temp_file = tts_handler.tempfile.NamedTemporaryFile

    def track_temp_file(*args, **kwargs):
        temp_file = real_temp_file(*args, **kwargs)
        temp_paths.append(Path(temp_file.name))
        return temp_file

    monkeypatch.setattr("tts_handler.tempfile.NamedTemporaryFile", track_temp_file)
    monkeypatch.setattr(
        "tts_handler.is_ffmpeg_installed",
        lambda: (_ for _ in ()).throw(OSError("ffmpeg lookup failed")),
    )

    with pytest.raises(OSError, match="ffmpeg lookup failed"):
        _generate_audio("hello", "alloy", "wav", 1.0)

    assert len(temp_paths) == 1
    assert not temp_paths[0].exists()


def test_wav_conversion_cleans_both_temp_files_when_process_cannot_start(monkeypatch):
    import pytest
    import tts_handler

    monkeypatch.setattr("tts_handler.edge_tts.Communicate", FakeCommunicate)
    monkeypatch.setattr("tts_handler.is_ffmpeg_installed", lambda: True)
    temp_paths = []
    real_temp_file = tts_handler.tempfile.NamedTemporaryFile

    def track_temp_file(*args, **kwargs):
        temp_file = real_temp_file(*args, **kwargs)
        temp_paths.append(Path(temp_file.name))
        return temp_file

    monkeypatch.setattr("tts_handler.tempfile.NamedTemporaryFile", track_temp_file)
    monkeypatch.setattr(
        "tts_handler.subprocess.run",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("ffmpeg unavailable")),
    )

    with pytest.raises(OSError, match="ffmpeg unavailable"):
        _generate_audio("hello", "alloy", "wav", 1.0)

    assert len(temp_paths) == 2
    assert all(not path.exists() for path in temp_paths)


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
