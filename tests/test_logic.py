import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import pytest
from handle_text import prepare_tts_input_with_context
from tts_handler import get_voices, speed_to_rate


def test_speed_to_rate_accepts_boundaries_and_common_values():
    assert speed_to_rate(0.25) == "-75%"
    assert speed_to_rate(1.0) == "+0%"
    assert speed_to_rate(1.5) == "+50%"
    assert speed_to_rate(4.0) == "+300%"


@pytest.mark.parametrize("speed", [0.24, 4.01, -1])
def test_speed_to_rate_rejects_values_outside_range(speed):
    with pytest.raises(ValueError, match="between 0.25 and 4.0"):
        speed_to_rate(speed)


def test_text_preparation_handles_markdown_html_and_emoji():
    text = prepare_tts_input_with_context(
        "# Title\n\nSee **bold** [docs](https://example.com), `x = 1`, 😀."
        "\n\n```\nsecret()\n```\n<br>"
    )

    assert text == "Title — Title\n\nSee bold docs, code snippet: x = 1, .\n\n(code block omitted)"


def test_get_voices_filters_language_without_network(monkeypatch):
    voices = [
        {"ShortName": "id-ID-Voice", "Gender": "Female", "Locale": "id-ID"},
        {"ShortName": "en-US-Voice", "Gender": "Male", "Locale": "en-US"},
    ]
    monkeypatch.setattr("edge_tts.list_voices", lambda: voices)

    assert get_voices("id-ID") == [
        {"name": "id-ID-Voice", "gender": "Female", "language": "id-ID"}
    ]
    assert get_voices("all") == [
        {"name": "id-ID-Voice", "gender": "Female", "language": "id-ID"},
        {"name": "en-US-Voice", "gender": "Male", "language": "en-US"},
    ]
