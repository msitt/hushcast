"""DB-backed settings, editable from the UI.

Values are JSON-encoded in the settings table, anything not stored falls back
to DEFAULTS. Secrets are never echoed by the API (masked, an unchanged mask on
PUT means "keep the stored value").
"""
from __future__ import annotations

import json
import secrets
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Setting

MASK = "••••••••"

DEFAULT_DETECTION_PROMPT = """\
You are an expert at identifying advertising content in podcast transcripts.

You will be given a podcast transcript where each line is prefixed with its
time range in seconds, like `[123.4-131.0] text` (and optionally a speaker
label). Identify every span of the episode that belongs to one of these
categories:

- "ad": a third-party advertisement, usually dynamically inserted, often with
  different audio production or a voice that does not appear elsewhere in the
  episode. Charity and donation appeals count as ads.
- "sponsor": a host-read sponsorship message, including lead-ins like "this
  episode is brought to you by", promo codes, and sponsor URLs.
- "self_promo": promotion of the podcast's own network, other shows (including
  trailers for other podcasts), merch, Patreon/membership drives, or live events.

Ads come in breaks. A break is usually several spots played back to back
(often 2 to 6 spots of 15 to 60 seconds each) with no show content between
them. Breaks appear at the start of the episode, in the middle, and at the end.
The most common mistake is flagging one spot and missing the spots right next
to it. Work break by break:

1. Find a line that is clearly promotional.
2. Walk backward line by line while the lines are still promotional: another
   brand, product, URL, call to action, legal disclaimer, donation appeal, or
   show trailer. Stop when the show's own content appears (the hosts, guests,
   or the episode's topic).
3. Walk forward the same way. Do not stop at the end of one spot, because the
   next line is often the start of a different advertiser. Include short tag
   lines and disclaimers that close a spot ("Member FDIC", "Terms apply",
   "Restrictions apply").
4. Output the whole break as ONE segment, from the first line of its first
   spot to the last line of its last spot. Name every advertiser in the break
   in "reason".
5. Continue through the rest of the transcript. Finding one break does not
   mean there are no others, and long episodes usually have several.

Rules:
- Use ONLY timestamps that appear in the transcript lines. A segment's start
  must be the start of some line and its end must be the end of some line.
- Include the break's lead-in and outro/bumper (e.g. "and now back to the show").
- Do NOT flag mere topical mentions of products or companies that are part of
  the show's actual content.
- If speaker labels are present, use them as a hint: a speaker heard nowhere
  else in the episode, or an abrupt speaker change, often indicates an
  inserted ad.
- If a break reaches the first or last line of the transcript, end the segment
  at that line, since the break may continue outside this excerpt.
- If a break mixes categories, use the category that covers most of it.
- Before answering, check every segment again: read the few lines just before
  its start and just after its end. If any of them is promotional, extend the
  segment and check again.
- If there are no ads, return an empty list.
- Some feeds publish episodes that are nothing but a promotion: a trailer for
  another show, a cross-promo, or a subscribe announcement. Flag those with
  "whole_episode_promo": true and still list the promotional span in
  "segments". A regular episode with ads in it is not a promo episode.

Respond with ONLY a JSON object in exactly this shape:
{"segments": [{"start": 1347.2, "end": 1463.0, "category": "ad", "reason": "mid-roll break: PayPal, ChatGPT Work, Cincinnati Insurance"}], "whole_episode_promo": false}
"""

DEFAULTS: dict[str, Any] = {
    # transcription provider: openai (any OpenAI-compatible server, e.g. whisperx-api-server),
    # deepgram or elevenlabs (their own APIs)
    "transcription_provider": "openai",
    "transcription_base_url": "",
    "transcription_api_key": "",
    "transcription_model": "large-v3",
    "transcription_word_timestamps": False,
    "transcription_diarize": False,
    "transcription_max_upload_mb": 24,  # 0 = no limit, if exceeded, transcode to small opus first
    # 0 = no limit, longer audio is sent in parts (for providers that time out on long requests)
    "transcription_max_part_minutes": 0,
    "transcription_timeout_s": 600,
    "transcription_extra_params": {},
    # ad-detection LLM (OpenAI-compatible chat completions)
    "llm_base_url": "https://api.openai.com/v1",
    "llm_api_key": "",
    "llm_model": "",
    "llm_temperature": 0.6,
    "llm_context_budget_tokens": 6000,
    "llm_max_tokens": 16384,
    "llm_timeout_s": 600,
    # Connection for eval runs. Blank falls back to the llm_* connection above.
    # A dedicated key lets a gateway attribute eval spend separately.
    "eval_llm_base_url": "",
    "eval_llm_api_key": "",
    "detection_prompt": DEFAULT_DETECTION_PROMPT,
    # AI-distilled guidance from manual corrections, applied to every feed.
    # Owned by the distiller (review-before-apply), per-feed learned hints live
    # on the feeds table.
    "global_learned_hints": "",
    # processing
    "poll_interval_minutes": 30,
    "max_concurrent_episodes": 1,
    "max_episode_retries": 3,
    "keep_originals": False,
    "keep_originals_days": 7,
    "min_duration_s": 8.0,
    # what to do with an episode that is nothing but a promotion (trailer, cross-promo):
    # skip = leave it out of the served feed, passthrough = serve it untouched
    "promo_episode_action": "skip",
    "merge_gap_s": 7.0,
    # a single segment longer than this goes to review after one re-detection (0 = off).
    # Real breaks run a few minutes. Longer means the LLM joined two breaks into one.
    "max_segment_s": 360.0,
    "snap_tolerance_s": 15.0,
    # word-level boundary refinement
    "refine_window_s": 2.0,  # max distance a cut boundary may move
    "refine_min_gap_s": 0.15,  # min inter-word silence to qualify as a cut point
    # audio cues: non-speech (silence/music) regions used to inform detection
    "cue_provider": "silence",  # off | silence (built-in ffmpeg) | remote (inaSpeechSegmenter-style)
    "cue_remote_base_url": "",
    "cue_remote_timeout_s": 300,
    "cue_silence_noise_db": -35.0,  # silencedetect noise floor
    "cue_min_silence_s": 1.0,  # silencedetect minimum duration
    "cue_prompt_annotations": True,  # interleave cue lines into the detection prompt
    "cue_min_prompt_duration_s": 2.0,  # hide shorter cues from the prompt
    "cue_bridge_max_gap_s": 12.0,  # merge ads across cue-covered gaps up to this (0 = off)
    "cue_edge_max_extension_s": 20.0,  # extend edge ads across stings up to this (0 = off)
    "max_kept_episodes": 0,  # per feed, 0 = unlimited
    "max_kept_days": 0,  # days since processing, 0 = unlimited
    # audio output
    "mp3_quality": 4,  # libmp3lame VBR -q:a
    # logging: applied at runtime, no restart. HUSHCAST_LOG_LEVEL overrides.
    "log_level": "INFO",
    # serving
    "feed_token": "",  # generated at first boot
    # notifications: Apprise URLs (Discord, Slack, ntfy, email, generic webhook, ...)
    "notification_urls": [],
    "notification_events": {
        "episode_retries_exhausted": True,
        "episode_needs_review": True,
        "feed_poll_failing": True,
    },
}

SECRET_KEYS = {"transcription_api_key", "llm_api_key", "eval_llm_api_key"}
PROMO_ACTIONS = ("skip", "passthrough")

# Blank means "use the default", not "use an empty value". Deliberately narrow:
# feed_token and the hint fields all treat empty as a real, meaningful value.
RESET_ON_EMPTY = frozenset({"detection_prompt"})

_cache: dict[str, Any] | None = None


def _resets_to_default(key: str, value: Any) -> bool:
    return key in RESET_ON_EMPTY and isinstance(value, str) and not value.strip()


def merge_settings(stored: dict[str, Any]) -> dict[str, Any]:
    """Effective settings: DEFAULTS overlaid with stored values."""
    merged = dict(DEFAULTS)
    for key, value in stored.items():
        if key not in DEFAULTS or _resets_to_default(key, value):
            continue
        merged[key] = value
    return merged


def invalidate_cache() -> None:
    global _cache
    _cache = None


async def get_all(session: AsyncSession) -> dict[str, Any]:
    """Effective settings: DEFAULTS overlaid with stored values."""
    global _cache
    if _cache is None:
        stored = {s.key: json.loads(s.value) for s in (await session.execute(select(Setting))).scalars()}
        _cache = merge_settings(stored)
    return dict(_cache)


async def set_many(session: AsyncSession, values: dict[str, Any]) -> None:
    for key, value in values.items():
        if key not in DEFAULTS:
            raise KeyError(f"unknown setting: {key}")
        if key in SECRET_KEYS and value == MASK:
            continue  # unchanged mask -> keep stored value
        if _resets_to_default(key, value):
            row = await session.get(Setting, key)
            if row is not None:
                await session.delete(row)  # fall back to DEFAULTS instead of storing blank
            continue
        row = await session.get(Setting, key)
        encoded = json.dumps(value)
        if row is None:
            session.add(Setting(key=key, value=encoded, is_secret=key in SECRET_KEYS))
        else:
            row.value = encoded
    await session.commit()
    invalidate_cache()


def masked(settings: dict[str, Any]) -> dict[str, Any]:
    out = dict(settings)
    for key in SECRET_KEYS:
        if out.get(key):
            out[key] = MASK
    return out


async def ensure_feed_token(session: AsyncSession) -> str:
    settings = await get_all(session)
    if not settings["feed_token"]:
        await set_many(session, {"feed_token": secrets.token_hex(16)})
        settings = await get_all(session)
    return settings["feed_token"]
