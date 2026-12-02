"""Deepgram pre-recorded transcription (`POST {base_url}/listen`).

The audio goes up as the raw request body and the options as query
parameters. Lines come from Deepgram's utterances, with punctuated words, so
sentence splitting and speaker labels work as they do for other providers.
"""
from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx

from .base import (
    ProviderCapabilities,
    Transcript,
    TranscriptionProvider,
    TranscriptionResult,
    TranscriptSegment,
    Word,
)
from .normalize import (
    audio_mime,
    finish_transcript,
    raise_for_status,
    segments_from_words,
    speaker_label,
)

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.deepgram.com/v1"
DEFAULT_MODEL = "nova-3"
UPLOAD_CHUNK_BYTES = 1 << 20


async def _file_chunks(path: Path) -> AsyncIterator[bytes]:
    with path.open("rb") as f:
        while chunk := f.read(UPLOAD_CHUNK_BYTES):
            yield chunk


def _query_value(value: Any) -> Any:
    """One option as a query parameter. Deepgram wants lowercase booleans, and a
    list becomes a repeated parameter (e.g. several `keyterm`s)."""
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, list):
        return [_query_value(v) for v in value]
    if isinstance(value, dict):
        return json.dumps(value)
    return str(value)


def _word(w: dict[str, Any]) -> dict[str, Any]:
    """A Deepgram word in the shared word-dict shape, keeping its punctuation."""
    return {
        "word": w.get("punctuated_word") or w.get("word") or "",
        "start": w.get("start"),
        "end": w.get("end"),
        "speaker": w.get("speaker"),
    }


class DeepgramTranscriber(TranscriptionProvider):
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
        return {"Authorization": f"Token {self.api_key}"} if self.api_key else {}

    def _params(self) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": self.model,
            "smart_format": "true",
            "punctuate": "true",
            "utterances": "true",
        }
        if self.diarize:
            params["diarize"] = "true"
        for k, v in self.extra_params.items():
            params[k] = _query_value(v)
        return params

    async def transcribe(self, audio_path: Path) -> TranscriptionResult:
        params = self._params()
        size = audio_path.stat().st_size
        log.info(
            "transcribe: uploading %s (%.1f MB) to Deepgram params=%s",
            audio_path.name, size / 1_000_000, params,
        )
        headers = {
            **self._headers(),
            "Content-Type": audio_mime(audio_path),
            "Content-Length": str(size),
        }
        timeout = httpx.Timeout(connect=30.0, read=self.timeout_s, write=self.timeout_s, pool=30.0)
        async with httpx.AsyncClient(timeout=timeout, transport=self.transport) as client:
            resp = await client.post(
                f"{self.base_url}/listen", params=params, headers=headers, content=_file_chunks(audio_path)
            )
        raise_for_status(resp)
        payload = resp.json()
        duration = (payload.get("metadata") or {}).get("duration") if isinstance(payload, dict) else None
        return TranscriptionResult(
            transcript=self._normalize(payload),
            raw_payload=payload,
            # Deepgram does not report a price per request
            cost_usd=None,
            audio_s=float(duration) if isinstance(duration, (int, float)) else None,
        )

    @staticmethod
    def _normalize(payload: dict[str, Any]) -> Transcript:
        results = payload.get("results") or {}
        channels = results.get("channels") or [{}]
        channel = channels[0] if isinstance(channels[0], dict) else {}
        alternatives = channel.get("alternatives") or [{}]
        alternative = alternatives[0] if isinstance(alternatives[0], dict) else {}

        segments: list[TranscriptSegment] = []
        for u in results.get("utterances") or []:
            if not isinstance(u, dict) or u.get("start") is None:
                continue
            # multichannel audio: only the first channel is transcribed for detection
            if u.get("channel", 0) != 0:
                continue
            words = [
                Word(
                    text=d["word"],
                    start=float(d["start"]),
                    end=float(d.get("end") or d["start"]),
                    speaker=speaker_label(d["speaker"]),
                )
                for d in (_word(w) for w in u.get("words") or [] if isinstance(w, dict))
                if d["start"] is not None and d["word"]
            ]
            text = (u.get("transcript") or "").strip() or " ".join(w.text for w in words)
            if not text:
                continue
            segments.append(
                TranscriptSegment(
                    text=text,
                    start=float(u["start"]),
                    end=float(u.get("end") or u["start"]),
                    speaker=speaker_label(u.get("speaker")),
                    words=words,
                )
            )
        if not segments:
            # utterances turned off through extra params: build lines from the words
            raw_words = [_word(w) for w in alternative.get("words") or [] if isinstance(w, dict)]
            segments = segments_from_words(raw_words)
        segments.sort(key=lambda s: (s.start, s.end))

        duration = (payload.get("metadata") or {}).get("duration")
        return finish_transcript(segments, language=channel.get("detected_language"), duration=duration)

    async def health_check(self) -> None:
        url = f"{self.base_url}/projects"
        async with httpx.AsyncClient(timeout=10.0, transport=self.transport) as client:
            try:
                resp = await client.get(url, headers=self._headers())
            except httpx.HTTPError as exc:
                raise RuntimeError(f"Deepgram unreachable: {exc}") from exc
        if resp.status_code in (401, 403):
            raise RuntimeError(f"Deepgram rejected the API key (HTTP {resp.status_code})")
        if resp.status_code >= 400:
            raise RuntimeError(f"Deepgram answered HTTP {resp.status_code} on {url}: {resp.text[:200]}")
