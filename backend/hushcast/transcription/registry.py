"""Which transcription client handles which `transcription_provider` value.

Adding a provider: write a module with a `TranscriptionProvider` subclass that
takes the settings dict, then list it here and in the settings page's
provider list (frontend `pages/settings/Transcription.tsx`), which also holds
the defaults filled in when someone picks it.
"""
from __future__ import annotations

from typing import Any

from .base import TranscriptionProvider
from .deepgram import DeepgramTranscriber
from .elevenlabs import ElevenLabsTranscriber
from .openai_compat import OpenAICompatTranscriber

PROVIDERS: dict[str, type[TranscriptionProvider]] = {
    "openai": OpenAICompatTranscriber,
    "deepgram": DeepgramTranscriber,
    "elevenlabs": ElevenLabsTranscriber,
}


def build_transcriber(settings: dict[str, Any]) -> TranscriptionProvider:
    name = settings.get("transcription_provider") or "openai"
    try:
        cls = PROVIDERS[name]
    except KeyError:
        raise RuntimeError(f"unknown transcription provider {name!r}") from None
    return cls(settings)  # type: ignore[call-arg]
