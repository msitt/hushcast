"""Shared pieces for turning a provider's response into a `Transcript`.

Each provider module translates its own response shape into plain word dicts
(`{"word", "start", "end", "speaker", "type"}`) or segments, and the helpers
here do the rest: building lines from words, separating sound tags, and the
final clean-up every transcript gets.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from ..errors import RateLimitError, parse_retry_after
from .base import Transcript, TranscriptSegment, Word

MIME_BY_EXT = {
    ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".mp4": "audio/mp4", ".aac": "audio/aac",
    ".ogg": "audio/ogg", ".opus": "audio/ogg", ".wav": "audio/wav", ".flac": "audio/flac",
}

# A provider segment longer than this is not a usable line (ElevenLabs Scribe
# answers with one segment for the whole file), so lines are built from the
# word timestamps instead.
COARSE_SEGMENT_S = 60.0

# A pause this long between two words starts a new line when lines are built
# from words, so no line stretches across music or dead air.
WORD_GAP_BREAK_S = 2.0


def audio_mime(path: Path) -> str:
    return MIME_BY_EXT.get(path.suffix.lower(), "application/octet-stream")


def raise_for_status(resp: httpx.Response) -> None:
    """Turn a failed transcription response into the error the worker expects."""
    if resp.status_code == 429:
        raise RateLimitError(
            f"transcription provider rate limited us: HTTP 429: {resp.text[:500]}",
            retry_after=parse_retry_after(resp.headers),
        )
    if resp.status_code != 200:
        raise RuntimeError(f"transcription failed: HTTP {resp.status_code}: {resp.text[:500]}")


def speaker_label(value: Any) -> str | None:
    """Speaker label as text. Providers that number speakers start at 0, which
    must not read as "no speaker"."""
    if value is None or value == "":
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return f"SPEAKER_{value:02d}"
    return str(value)


def split_audio_events(raw_words: list[Any]) -> tuple[list[Any], list[tuple[float, float]]]:
    """Separate spoken words from sound tags.

    Scribe lists non-speech sounds among the words, as entries like
    `{"word": "[upbeat music]", "type": "audio_event"}`. They are not speech, so
    they leave the transcript. The music ones come back as time ranges, which
    the cues step turns into music cues.
    """
    spoken: list[Any] = []
    music: list[tuple[float, float]] = []
    for w in raw_words:
        if not (isinstance(w, dict) and w.get("type") == "audio_event"):
            spoken.append(w)
            continue
        label = str(w.get("word") or w.get("text") or "").lower()
        if "music" in label and w.get("start") is not None:
            start = float(w["start"])
            end = float(w.get("end", start))
            if end > start:
                music.append((start, end))
    return spoken, music


def parse_words(raw_words: list[Any]) -> list[Word]:
    """Word objects from a provider's raw word list, skipping unusable entries."""
    return [
        Word(
            text=w.get("word") or w.get("text") or "",
            start=float(w["start"]),
            end=float(w.get("end", w["start"])),
            speaker=speaker_label(w.get("speaker")),
        )
        for w in raw_words
        if isinstance(w, dict) and w.get("start") is not None
    ]


def _segment_from_run(run: list[Word]) -> TranscriptSegment:
    return TranscriptSegment(
        text=" ".join(w.text for w in run),
        start=run[0].start,
        end=max(w.end for w in run),
        speaker=run[0].speaker,
        words=list(run),
    )


def segments_from_words(raw_words: list[Any]) -> list[TranscriptSegment]:
    """Build segments for a provider that times words but returns no segments.

    Gemini-style transcription endpoints answer with a flat word array and no
    segmentation at all, which leaves detection with no boundary to cut at. One
    segment per run of consecutive same-speaker words, broken at long pauses,
    gives it something real, and sentence splitting divides those further. The
    synthesized text is joined from the same words it carries, so the two align
    token for token and the split lands on exact word timings rather than
    prorated ones.
    """
    words = [w for w in parse_words(raw_words) if w.text.strip()]
    if not words:
        return []
    segments: list[TranscriptSegment] = []
    run: list[Word] = []
    for w in sorted(words, key=lambda w: (w.start, w.end)):
        if run and (w.speaker != run[0].speaker or w.start - run[-1].end >= WORD_GAP_BREAK_S):
            segments.append(_segment_from_run(run))
            run = []
        run.append(w)
    segments.append(_segment_from_run(run))
    return segments


def distribute_words(segments: list[TranscriptSegment], raw_words: list[Any]) -> None:
    """Assign a payload-level word list to segments by time (word midpoint).

    A word whose midpoint falls between two segments (timestamp drift) goes to
    whichever segment edge is nearer.
    """
    words = parse_words(raw_words)
    if not words or not segments:
        return
    ordered = sorted(segments, key=lambda s: (s.start, s.end))
    i = 0
    for w in sorted(words, key=lambda w: (w.start, w.end)):
        mid = (w.start + w.end) / 2
        while i + 1 < len(ordered) and ordered[i].end < mid:
            i += 1
        # mid may sit in the gap before ordered[i], the previous segment wins
        # when its trailing edge is nearer
        if i > 0 and mid < ordered[i].start and mid - ordered[i - 1].end < ordered[i].start - mid:
            ordered[i - 1].words.append(w)
        else:
            ordered[i].words.append(w)


def _speaker_runs(words: list[Word]) -> list[list[Word]]:
    """Words grouped into runs of one speaker. An unlabeled word stays with the
    run it falls in, so it never starts a new one."""
    runs: list[list[Word]] = []
    current: str | None = None
    for w in words:
        if runs and (w.speaker is None or current is None or w.speaker == current):
            runs[-1].append(w)
        else:
            runs.append([w])
        current = w.speaker or current
    return runs


def split_at_speaker_changes(segments: list[TranscriptSegment]) -> list[TranscriptSegment]:
    """Split each segment where its word-level speaker changes.

    Providers group words into lines by pauses, not by who is talking: a
    Deepgram utterance can hold the end of one speaker's turn and the start of
    the next, labeled with whoever spoke more. Every line split from it later
    would carry that one label. The word labels are right, so each piece takes
    its speaker from its own words.
    """
    out: list[TranscriptSegment] = []
    for seg in segments:
        runs = _speaker_runs(seg.words)
        labels = [next((w.speaker for w in run if w.speaker), None) for run in runs]
        if len(runs) <= 1:
            if labels and labels[0]:
                seg.speaker = labels[0]
            out.append(seg)
            continue
        tokens = seg.text.split()
        aligned = len(tokens) == len(seg.words)
        i = 0
        for n, (run, label) in enumerate(zip(runs, labels, strict=True)):
            text = " ".join(tokens[i : i + len(run)]) if aligned else " ".join(w.text.strip() for w in run)
            i += len(run)
            out.append(
                TranscriptSegment(
                    text=text,
                    start=seg.start if n == 0 else run[0].start,
                    end=seg.end if n == len(runs) - 1 else max(w.end for w in run),
                    speaker=label or seg.speaker,
                    words=run,
                )
            )
    return out


def finish_transcript(
    segments: list[TranscriptSegment],
    *,
    language: str | None,
    duration: float | None,
    music: list[tuple[float, float]] | None = None,
) -> Transcript:
    """The clean-up every provider's transcript gets before it is stored."""
    segments = split_at_speaker_changes(segments)
    # Some providers echo a placeholder speaker (e.g. "SPEAKER_00") on every
    # segment even when they didn't actually diarize. A single distinct
    # speaker across the whole transcript carries no information, so strip
    # it rather than waste LLM tokens tagging every line identically.
    distinct_speakers = {s.speaker for s in segments if s.speaker}
    if len(distinct_speakers) <= 1:
        for s in segments:
            s.speaker = None
            for w in s.words:
                w.speaker = None
    if not duration and segments:
        duration = segments[-1].end
    return Transcript(language=language, duration=float(duration or 0.0), segments=segments, music=music or [])
