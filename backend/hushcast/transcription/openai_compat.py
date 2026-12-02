"""OpenAI-compatible transcription client.

Covers local or cloud endpoints that speak `POST {base_url}/audio/transcriptions`
with `response_format=verbose_json`.
Diarization/speaker fields are whisperx extensions, absence is tolerated.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import httpx

from ..detection.llm import reported_cost
from .base import (
    ProviderCapabilities,
    Transcript,
    TranscriptionProvider,
    TranscriptionResult,
    TranscriptSegment,
    Word,
)
from .normalize import (
    COARSE_SEGMENT_S,
    audio_mime,
    distribute_words,
    finish_transcript,
    raise_for_status,
    segments_from_words,
    speaker_label,
    split_audio_events,
)

log = logging.getLogger(__name__)


class OpenAICompatTranscriber(TranscriptionProvider):
    def __init__(self, settings: dict[str, Any]):
        super().__init__(settings["transcription_base_url"])
        self.api_key = settings["transcription_api_key"]
        self.model = settings["transcription_model"]
        self.word_timestamps = bool(settings["transcription_word_timestamps"])
        self.diarize = bool(settings["transcription_diarize"])
        self.timeout_s = float(settings["transcription_timeout_s"])
        self.extra_params = settings["transcription_extra_params"] or {}

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(supports_word_timestamps=True, supports_diarization=True)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def _endpoint(self) -> str:
        return f"{self.base_url}/audio/transcriptions"

    async def transcribe(self, audio_path: Path) -> TranscriptionResult:
        if not self.base_url:
            raise RuntimeError("transcription_base_url is not configured")

        data: dict[str, Any] = {"model": self.model, "response_format": "verbose_json"}
        granularities = ["segment"]
        if self.word_timestamps:
            granularities.append("word")
        data["timestamp_granularities[]"] = granularities
        if self.diarize:
            data["diarize"] = "true"
        for k, v in self.extra_params.items():
            data[k] = self._form_value(v)

        mime = audio_mime(audio_path)
        log.info(
            "transcribe: uploading %s (%.1f MB) model=%s params=%s",
            audio_path.name,
            audio_path.stat().st_size / 1_000_000,
            self.model,
            {k: v for k, v in data.items() if k != "model"},
        )
        timeout = httpx.Timeout(connect=30.0, read=self.timeout_s, write=self.timeout_s, pool=30.0)
        async with httpx.AsyncClient(timeout=timeout, transport=self.transport) as client:
            with audio_path.open("rb") as f:
                resp = await client.post(
                    self._endpoint(),
                    headers=self._headers(),
                    data=data,
                    files={"file": (audio_path.name, f, mime)},
                )
        raise_for_status(resp)
        payload = resp.json()
        duration = payload.get("duration") if isinstance(payload, dict) else None
        return TranscriptionResult(
            transcript=self._normalize(payload),
            raw_payload=payload,
            cost_usd=reported_cost(payload, resp.headers),
            audio_s=float(duration) if isinstance(duration, (int, float)) else None,
        )

    @staticmethod
    def _form_value(value: Any) -> Any:
        """One extra param as a multipart form value.

        A list becomes a repeated field. An object goes out as JSON text, which
        is how OpenRouter takes `provider` options in a form upload.
        """
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            return json.dumps(value)
        return str(value)

    @staticmethod
    def _normalize(payload: dict[str, Any]) -> Transcript:
        raw_segments = payload.get("segments") or []
        # OpenAI/Groq put word timestamps in a top-level "words" array, not
        # nested per segment, whisperx-api-server nests the aligned result:
        # {"segments": {"segments": [...], "word_segments": [...]}}.
        top_words = payload.get("words")
        if isinstance(raw_segments, dict):
            top_words = top_words or raw_segments.get("word_segments")
            raw_segments = raw_segments.get("segments") or []
        music: list[tuple[float, float]] = []
        if isinstance(top_words, list):
            top_words, music = split_audio_events(top_words)

        segments: list[TranscriptSegment] = []
        for s in raw_segments:
            if not isinstance(s, dict):
                continue
            words = [
                Word(
                    text=w.get("word") or w.get("text") or "",
                    start=float(w.get("start", 0.0)),
                    end=float(w.get("end", 0.0)),
                    speaker=speaker_label(w.get("speaker")),
                )
                for w in (s.get("words") or [])
                if isinstance(w, dict) and w.get("start") is not None
            ]
            segments.append(
                TranscriptSegment(
                    text=(s.get("text") or "").strip(),
                    start=float(s.get("start", 0.0)),
                    end=float(s.get("end", 0.0)),
                    speaker=speaker_label(s.get("speaker")),
                    words=words,
                )
            )
        coarse = any(s.end - s.start > COARSE_SEGMENT_S for s in segments)
        if coarse and len(segments) == 1 and not top_words and not segments[0].words:
            raise RuntimeError(
                f"transcription returned one segment of {segments[0].end - segments[0].start:.0f}s and no "
                "word timestamps, so lines cannot be timed. Turn on word timestamps for this provider."
            )
        if top_words and (not segments or coarse):
            segments = segments_from_words(top_words)
        elif top_words and not any(s.words for s in segments):
            distribute_words(segments, top_words)
        return finish_transcript(
            segments, language=payload.get("language"), duration=payload.get("duration"), music=music
        )

    async def health_check(self) -> None:
        if not self.base_url:
            raise RuntimeError("transcription_base_url is not configured")
        root = self.base_url.removesuffix("/v1")
        last: Exception | None = None
        async with httpx.AsyncClient(timeout=10.0, transport=self.transport) as client:
            # Authenticated endpoints first (whisperx /info, generic /v1/models) so a
            # bad API key fails the test, whisperx /healthcheck is deliberately
            # unauthenticated and only proves reachability, so it comes last.
            for url in (f"{root}/info", f"{root}/v1/models", f"{root}/healthcheck"):
                try:
                    resp = await client.get(url, headers=self._headers())
                except httpx.HTTPError as exc:
                    last = exc
                    continue
                if resp.status_code in (401, 403):
                    raise RuntimeError(
                        f"server reachable but rejected the API key (HTTP {resp.status_code} on {url})"
                    )
                if resp.status_code < 400:
                    return
            raise RuntimeError(f"transcription server unreachable: {last or 'no endpoint responded'}")
