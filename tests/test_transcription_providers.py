"""Deepgram and ElevenLabs clients: what they send, and how responses become transcripts.

The fixtures follow the response shapes in each provider's API reference.
"""
import json
from pathlib import Path

import httpx
import pytest

from hushcast.errors import RateLimitError
from hushcast.settings_store import DEFAULTS
from hushcast.transcription import sentences
from hushcast.transcription.deepgram import DeepgramTranscriber
from hushcast.transcription.elevenlabs import ElevenLabsTranscriber
from hushcast.transcription.openai_compat import OpenAICompatTranscriber
from hushcast.transcription.registry import build_transcriber

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def settings(**overrides) -> dict:
    return {**DEFAULTS, "transcription_api_key": "secret", **overrides}


@pytest.fixture
def audio(tmp_path: Path) -> Path:
    path = tmp_path / "episode.mp3"
    path.write_bytes(b"\xff\xfb" + b"\x00" * 4096)
    return path


def capture(payload: dict, status: int = 200, headers: dict | None = None):
    """A transport that records each request and answers with `payload`."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        request.read()
        seen.append(request)
        return httpx.Response(status, json=payload, headers=headers or {})

    return httpx.MockTransport(handler), seen


# registry


def test_registry_picks_the_configured_client():
    assert isinstance(build_transcriber(settings()), OpenAICompatTranscriber)
    assert isinstance(build_transcriber(settings(transcription_provider="deepgram")), DeepgramTranscriber)
    assert isinstance(build_transcriber(settings(transcription_provider="elevenlabs")), ElevenLabsTranscriber)


def test_registry_rejects_unknown_provider():
    with pytest.raises(RuntimeError, match="unknown transcription provider"):
        build_transcriber(settings(transcription_provider="nope"))


def test_blank_base_url_uses_the_provider_default():
    assert DeepgramTranscriber(settings()).base_url == "https://api.deepgram.com/v1"
    assert ElevenLabsTranscriber(settings()).base_url == "https://api.elevenlabs.io/v1"
    assert DeepgramTranscriber(settings(transcription_base_url="http://proxy/v1/")).base_url == "http://proxy/v1"


# Deepgram


async def test_deepgram_request(audio: Path):
    transport, seen = capture(load("deepgram_listen.json"))
    client = DeepgramTranscriber(settings(
        transcription_model="nova-3",
        transcription_diarize=True,
        transcription_extra_params={"keyterm": ["Acme", "Hushcast"], "filler_words": False},
    ))
    client.transport = transport
    await client.transcribe(audio)

    (req,) = seen
    assert req.method == "POST"
    assert req.url.path == "/v1/listen"
    assert req.headers["authorization"] == "Token secret"
    assert req.headers["content-type"] == "audio/mpeg"
    assert req.headers["content-length"] == str(audio.stat().st_size)
    assert req.content == audio.read_bytes()
    params = req.url.params
    assert params["model"] == "nova-3"
    assert params["smart_format"] == "true"
    assert params["utterances"] == "true"
    assert params["diarize"] == "true"
    assert params.get_list("keyterm") == ["Acme", "Hushcast"]
    assert params["filler_words"] == "false"


async def test_deepgram_no_diarize_param_when_off(audio: Path):
    transport, seen = capture(load("deepgram_listen.json"))
    client = DeepgramTranscriber(settings(transcription_diarize=False))
    client.transport = transport
    await client.transcribe(audio)
    assert "diarize" not in seen[0].url.params


async def test_deepgram_result(audio: Path):
    payload = load("deepgram_listen.json")
    transport, _ = capture(payload)
    client = DeepgramTranscriber(settings())
    client.transport = transport
    result = await client.transcribe(audio)

    assert result.raw_payload == payload
    assert result.audio_s == 21.5
    assert result.cost_usd is None
    t = result.transcript
    assert t.language == "en"
    assert t.duration == 21.5
    assert [s.text for s in t.segments] == [
        "Welcome back to the show.",
        "This episode is brought to you by Acme. Use code pod.",
    ]
    assert [s.speaker for s in t.segments] == ["SPEAKER_00", "SPEAKER_01"]
    assert [w.text for w in t.segments[0].words] == ["Welcome", "back", "to", "the", "show."]
    assert t.segments[1].words[0].start == 12.0


def test_deepgram_lines_split_at_sentences():
    # punctuated words line up with the utterance text, so sentence splitting
    # cuts on exact word timings
    t = sentences.split_at_sentences(DeepgramTranscriber._normalize(load("deepgram_listen.json")))
    assert [s.text for s in t.segments] == [
        "Welcome back to the show.",
        "This episode is brought to you by Acme.",
        "Use code pod.",
    ]
    assert t.segments[2].start == 14.2


def test_deepgram_without_utterances_builds_lines_from_words():
    payload = load("deepgram_listen.json")
    del payload["results"]["utterances"]
    t = DeepgramTranscriber._normalize(payload)
    # broken at the speaker change and the long pause
    assert [s.text for s in t.segments] == [
        "Welcome back to the show.",
        "This episode is brought to you by Acme. Use code pod.",
    ]


def test_deepgram_utterance_spanning_a_speaker_change_is_split():
    # Deepgram breaks utterances at pauses, not speaker changes, and labels a
    # mixed one with whoever spoke more. Seen in production: the host's
    # question carried the guest's label.
    words = [
        ("What's", 0.0, 0.4, 0), ("changed?", 0.4, 1.0, 0),
        ("I", 1.4, 1.5, 1), ("mean,", 1.5, 1.8, 1), ("well,", 1.8, 2.0, 1), ("the", 2.0, 2.1, 1),
        ("warehouse", 2.1, 2.6, 1), ("is", 2.6, 2.7, 1), ("for", 2.7, 2.9, 1), ("sale", 2.9, 3.2, 1),
    ]
    payload = {
        "metadata": {"duration": 4.0},
        "results": {"channels": [{"alternatives": [{}]}], "utterances": [{
            "start": 0.0, "end": 3.2, "channel": 0, "speaker": 1,
            "transcript": "What's changed? I mean, well, the warehouse is for sale",
            "words": [
                {"word": w.lower(), "punctuated_word": w, "start": s, "end": e, "speaker": sp}
                for w, s, e, sp in words
            ],
        }]},
    }
    t = DeepgramTranscriber._normalize(payload)
    assert [(s.speaker, s.text, s.start, s.end) for s in t.segments] == [
        ("SPEAKER_00", "What's changed?", 0.0, 1.0),
        ("SPEAKER_01", "I mean, well, the warehouse is for sale", 1.4, 3.2),
    ]
    assert all(w.speaker == s.speaker for s in t.segments for w in s.words)


def test_deepgram_single_speaker_dropped():
    payload = load("deepgram_listen.json")
    for u in payload["results"]["utterances"]:
        u["speaker"] = 0
        for w in u["words"]:
            w["speaker"] = 0
    t = DeepgramTranscriber._normalize(payload)
    assert all(s.speaker is None for s in t.segments)


async def test_deepgram_rate_limit(audio: Path):
    transport, _ = capture({"err_code": "TOO_MANY_REQUESTS"}, status=429, headers={"retry-after": "7"})
    client = DeepgramTranscriber(settings())
    client.transport = transport
    with pytest.raises(RateLimitError) as exc:
        await client.transcribe(audio)
    assert exc.value.retry_after == 7


async def test_deepgram_health_check_rejects_bad_key():
    transport, seen = capture({"err_code": "INVALID_AUTH"}, status=401)
    client = DeepgramTranscriber(settings())
    client.transport = transport
    with pytest.raises(RuntimeError, match="rejected the API key"):
        await client.health_check()
    assert seen[0].url.path == "/v1/projects"


async def test_deepgram_health_check_ok():
    transport, _ = capture({"projects": []})
    client = DeepgramTranscriber(settings())
    client.transport = transport
    await client.health_check()


# ElevenLabs


async def test_elevenlabs_request(audio: Path):
    transport, seen = capture(load("elevenlabs_scribe.json"))
    client = ElevenLabsTranscriber(settings(
        transcription_model="scribe_v3",
        transcription_diarize=True,
        transcription_extra_params={"num_speakers": 2, "tag_audio_events": True},
    ))
    client.transport = transport
    await client.transcribe(audio)

    (req,) = seen
    assert req.url.path == "/v1/speech-to-text"
    assert req.headers["xi-api-key"] == "secret"
    assert "authorization" not in req.headers
    body = req.content.decode("latin-1")
    for name, value in [
        ("model_id", "scribe_v3"),
        ("timestamps_granularity", "word"),
        ("diarize", "true"),
        ("num_speakers", "2"),
        ("tag_audio_events", "true"),
    ]:
        assert f'name="{name}"\r\n\r\n{value}\r\n' in body
    assert 'name="file"; filename="episode.mp3"' in body


async def test_elevenlabs_result(audio: Path):
    payload = load("elevenlabs_scribe.json")
    transport, _ = capture(payload)
    client = ElevenLabsTranscriber(settings(transcription_diarize=True))
    client.transport = transport
    result = await client.transcribe(audio)

    assert result.raw_payload == payload
    assert result.cost_usd is None
    t = result.transcript
    assert t.language == "eng"
    assert [s.text for s in t.segments] == [
        "Welcome back to the show.",
        "This episode is brought to you by Acme.",
    ]
    assert [s.speaker for s in t.segments] == ["speaker_0", "speaker_1"]
    # spacing entries are not words, and the sound tag left the text
    assert len(t.segments[0].words) == 5
    assert t.music == [(2.0, 11.5)]
    assert t.duration == 13.9
    assert result.audio_s == 13.9


def test_elevenlabs_reported_duration_wins_over_last_word():
    payload = load("elevenlabs_scribe.json")
    payload["audio_duration_secs"] = 20.25
    assert ElevenLabsTranscriber._normalize(payload).duration == 20.25


def test_elevenlabs_multichannel_uses_first_channel():
    single = load("elevenlabs_scribe.json")
    t = ElevenLabsTranscriber._normalize({"transcripts": [single, {"words": []}]})
    assert len(t.segments) == 2


def test_elevenlabs_text_without_words_is_an_error():
    with pytest.raises(RuntimeError, match="without word timestamps"):
        ElevenLabsTranscriber._normalize({"language_code": "eng", "text": "hello there", "words": []})


async def test_elevenlabs_health_check_accepts_a_key_without_account_access():
    transport, seen = capture(
        {"detail": {"status": "missing_permissions", "message": "The API key is missing user_read"}},
        status=401,
    )
    client = ElevenLabsTranscriber(settings())
    client.transport = transport
    await client.health_check()
    assert seen[0].url.path == "/v1/user"


async def test_elevenlabs_health_check_rejects_bad_key():
    transport, _ = capture({"detail": {"status": "invalid_api_key"}}, status=401)
    client = ElevenLabsTranscriber(settings())
    client.transport = transport
    with pytest.raises(RuntimeError, match="rejected the API key"):
        await client.health_check()
