"""ElevenLabs Scribe transcription (`POST {base_url}/speech-to-text`).

Scribe answers with one flat word list: spoken words, the spaces between
them, and sound tags like "[music]". Lines are built from the words, and music
tags become music cues.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import httpx

from .base import (
    ProviderCapabilities,
    Transcript,
    TranscriptionProvider,
    TranscriptionResult,
)
from .normalize import (
    audio_mime,
    finish_transcript,
    raise_for_status,
    segments_from_words,
    split_audio_events,
)

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.elevenlabs.io/v1"
DEFAULT_MODEL = "scribe_v3"


def _form_value(value: Any) -> Any:
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, list):
        return [_form_value(v) for v in value]
    if isinstance(value, dict):
        return json.dumps(value)
    return str(value)


class ElevenLabsTranscriber(TranscriptionProvider):
    def __init__(self, settings: dict[str, Any]):
        super().__init__(settings.get("transcription_base_url") or DEFAULT_BASE_URL)
        self.api_key = settings["transcription_api_key"]
        self.model = settings.get("transcription_model") or DEFAULT_MODEL
        self.diarize = bool(settings["transcription_diarize"])
        self.timeout_s = float(settings["transcription_timeout_s"])
        self.extra_params = settings["transcription_extra_params"] or {}

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(supports_word_timestamps=True, supports_diarization=True)

    def _headers(self) -> dict[str, str]:
        return {"xi-api-key": self.api_key} if self.api_key else {}

    def _form(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "model_id": self.model,
            # lines are built from word timings, so they are always needed
            "timestamps_granularity": "word",
            "diarize": "true" if self.diarize else "false",
        }
        for k, v in self.extra_params.items():
            data[k] = _form_value(v)
        return data

    async def transcribe(self, audio_path: Path) -> TranscriptionResult:
        data = self._form()
        log.info(
            "transcribe: uploading %s (%.1f MB) to ElevenLabs params=%s",
            audio_path.name, audio_path.stat().st_size / 1_000_000, data,
        )
        timeout = httpx.Timeout(connect=30.0, read=self.timeout_s, write=self.timeout_s, pool=30.0)
        async with httpx.AsyncClient(timeout=timeout, transport=self.transport) as client:
            with audio_path.open("rb") as f:
                resp = await client.post(
                    f"{self.base_url}/speech-to-text",
                    headers=self._headers(),
                    data=data,
                    files={"file": (audio_path.name, f, audio_mime(audio_path))},
                )
        raise_for_status(resp)
        payload = resp.json()
        transcript = self._normalize(payload)
        return TranscriptionResult(
            transcript=transcript,
            raw_payload=payload,
            # ElevenLabs bills in plan credits and reports no price per request
            cost_usd=None,
            audio_s=transcript.duration or None,
        )

    @staticmethod
    def _normalize(payload: dict[str, Any]) -> Transcript:
        # multichannel requests answer with one transcript per channel, only
        # the first is used for detection
        body = payload
        if isinstance(payload.get("transcripts"), list) and payload["transcripts"]:
            first = payload["transcripts"][0]
            body = first if isinstance(first, dict) else {}

        raw = [
            {
                "word": w.get("text") or "",
                "start": w.get("start"),
                "end": w.get("end"),
                "speaker": w.get("speaker_id"),
                "type": w.get("type"),
            }
            for w in body.get("words") or []
            if isinstance(w, dict) and w.get("type") != "spacing"
        ]
        spoken, music = split_audio_events(raw)
        segments = segments_from_words(spoken)
        if not segments and (body.get("text") or "").strip():
            raise RuntimeError(
                "ElevenLabs returned text without word timestamps, so lines cannot be timed. "
                "Remove timestamps_granularity from extra params."
            )
        # audio_duration_secs is optional in the response, the last timed word
        # is the fallback
        duration = payload.get("audio_duration_secs") or body.get("audio_duration_secs")
        if not isinstance(duration, (int, float)) or duration <= 0:
            ends = [float(w["end"]) for w in raw if w.get("end") is not None]
            duration = max(ends) if ends else None
        return finish_transcript(segments, language=body.get("language_code"), duration=duration, music=music)

    async def health_check(self) -> None:
        url = f"{self.base_url}/user"
        async with httpx.AsyncClient(timeout=10.0, transport=self.transport) as client:
            try:
                resp = await client.get(url, headers=self._headers())
            except httpx.HTTPError as exc:
                raise RuntimeError(f"ElevenLabs unreachable: {exc}") from exc
        # A key limited to speech-to-text may not read the account. ElevenLabs
        # then says the key lacks a permission, which still proves it is valid.
        if resp.status_code == 401 and "missing_permissions" in resp.text:
            return
        if resp.status_code in (401, 403):
            raise RuntimeError(f"ElevenLabs rejected the API key (HTTP {resp.status_code})")
        if resp.status_code >= 400:
            raise RuntimeError(f"ElevenLabs answered HTTP {resp.status_code} on {url}: {resp.text[:200]}")
