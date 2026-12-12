# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Notes for the next release are collected in [changelog.d/](changelog.d/) and are combined into this file when a release is cut.

## [1.10.3] - 2026-12-12

### Changed

- Updated dependencies.

### Fixed

- Ad cuts no longer drift off a clean line break when the transcript has no pause there. This left a sponsor read's lead-in (like "But before we tell that story,") in the episode, or cut the last words of the show before it.

## [1.10.2] - 2026-12-03

### Fixed

- With speaker diarization on, lines where one speaker hands off to another no longer carry the wrong speaker's label. This mostly affected Deepgram transcripts of interviews.

## [1.10.1] - 2026-12-02

### Changed

- Updated dependencies.

## [1.10.0] - 2026-12-02

### Added

- Transcribe with Deepgram or ElevenLabs directly, without OpenRouter. Pick the provider in Settings → Transcription. Each episode goes out in one request, so speaker labels stay consistent across the whole episode.

## [1.9.1] - 2026-11-26

### Fixed

- Marking the last or first lines of an ad block as not an ad now also covers the silence between those lines and the block's edge. Before, that silence stayed marked as an ad: a tiny extra cut in the audio and an extra ad block in eval ground truth.

## [1.9.0] - 2026-11-26

### Added

- Evals: retry a finished run's failed detections, or a single detection from the episode timeline, instead of running the whole model again.

### Changed

- Eval scoring no longer counts up to 30 seconds of silence or untranscribed audio at the edge of an ad as cut show or a missed ad. Transcribers like Whisper often leave such gaps blank, so where a cut lands in one says nothing about the model.

### Fixed

- Re-saving an eval label first saved before 1.8.0 no longer marks the existing eval results for that episode as stale.

## [1.8.0] - 2026-11-25

### Added

- The System page and each episode's LLM calls show what ad detection cost, for providers that report it (such as OpenRouter). Past calls through OpenRouter are counted too.
- API key fields now have show and copy buttons, so a saved key can be viewed or copied out of the app. Saved keys are still never sent to the browser unless you ask to see one.
- Transcription works with providers that return one block of text plus word timings, such as ElevenLabs
  Scribe through OpenRouter. Lines are built from the word timings (word timestamps must be on), and music
  the provider reports is used as audio cues for ad detection.
- New "Max part length" transcription setting sends long episodes in parts, for providers that time out on
  long audio.
- Speaker labels from providers that number speakers from 0 are no longer dropped.
- The System page shows what transcription cost, for providers that report it (such as OpenRouter).
- Transcription extra params can hold nested options, such as OpenRouter's per-provider settings.

### Fixed

- Detection no longer fails when a reasoning model spends its whole token limit thinking and returns an empty reply. The reply is retried like other malformed output, and the episode's LLM history says why.
- Marking part of a detected ad as "not an ad" now keeps that audio in the cut episode. Before, the whole detected block was still removed. Reprocess affected episodes from the cut step to fix them.

## [1.7.0] - 2026-11-24

### Added

- Episode pages show the detected segments on a timeline, with ads, your corrections, and optional ranges drawn differently. Click a segment to open it in the transcript.
- Detection now catches a single ad segment longer than any real ad break, which usually means the model joined two breaks and would cut the show in between. Detection runs once more, and if the new result has one too, the episode is held for review. The limit (6 minutes by default) is under Settings → Ad detection, and evals report how often each model needed the re-detection.

## [1.6.0] - 2026-11-23

### Added

- Evals: mark audio that is fine to cut or to keep (network idents, bumpers, teasers) as optional from an episode's transcript. Models are not scored on optional ranges, and Results shows how much of them each model cut.

## [1.5.0] - 2026-11-23

### Added

- Detection evals, on the new Evals page. Mark an episode's corrected segments as verified ground truth from its Eval label panel (or exclude it, for example when its transcript is bad), run any number of models over the verified set, and compare them: content cut and ads missed are scored separately, with a cost versus error chart and a per-episode timeline of where each model's cuts fell. Eval runs can use their own endpoint and API key, so a gateway can report their spend separately. See docs/evals.md.
- Expired episodes show a transcript rebuilt from the detection prompt, so they can still be reviewed and corrected.

### Changed

- Updated dependencies.

## [1.4.3] - 2026-11-16

### Changed

- Updated dependencies.

## [1.4.2] - 2026-10-28

### Changed

- Updated dependencies.

### Removed

- Removed confidence scores from ad detection. The LLM rated nearly every segment 0.9 or higher, so the "Min confidence" setting never filtered anything and the scores told you little. The setting and the Confidence column on the episode page are gone, and the default prompt no longer asks for a score. If you customized the detection prompt, you can remove the "confidence" field from its example output.

## [1.4.1] - 2026-10-23

### Changed

- Updated dependencies.

## [1.4.0] - 2026-09-23

### Added

- Promo-only episodes (a trailer or cross-promo for another show) are recognized as such instead of tripping the detection safety limit. By default they are left out of the served feed. A new "Promo-only episodes" setting under Ad detection can serve them untouched instead.

### Changed

- The default LLM context budget for new installs drops from 90k to 6k tokens, so transcripts are sent to the model in smaller overlapping chunks. Smaller windows detect ads more reliably. Existing installs keep their saved value, lower it under Settings → Ad detection to get the same behavior.
- The default detection prompt now treats ads as breaks of several back-to-back spots, so ads sitting right next to an already detected ad are less likely to be missed. It also covers charity appeals and trailers for other podcasts. If you saved a copy of the old default in settings, clear the prompt field to pick up the new one.
- When ad detection would cut more than half an episode, the episode now waits for review instead of being retried as a failure. Retrying only ever "succeeded" by under-detecting. The detected segments stay visible so you can mark what is not an ad and cut as shown, run detection again, or dismiss. A "needs review" notification and a dashboard alert point at these episodes.

## [1.3.0] - 2026-09-14

### Added

- Search for podcasts by name when adding one. The Add podcast dialog now searches the Apple Podcasts directory as you type and shows matches with artwork, publisher, genre, episode count, latest episode age, and feed host so you can pick the right one when several shows share a name. Pasting an RSS URL still works as before.
- Support transcription services that return word-level timestamps without
  their own segmentation. Episodes from these services previously failed with
  "transcription returned no segments".

### Fixed

- Clearing the detection prompt in settings now really does restore the built-in default. It previously saved an empty prompt, which degraded ad detection until you pasted something back in.

## [1.2.1] - 2026-09-06

### Fixed

- Fixed a migration bug introduced in 1.2.0 that broke startup for existing installs: `Cannot add a NOT NULL column with default value NULL` on `feeds.consecutive_poll_failures`.

## [1.2.0] - 2026-09-05

### Added

- Notifications: get pinged when something needs your attention (an episode exhausts its retries, or a source feed keeps failing to poll), delivered via [Apprise](https://github.com/caronc/apprise) to Discord, Slack, ntfy, email, Telegram, a generic webhook, or any of its other supported services. Configured under Settings → Notifications, with a "Send test notification" button.

### Changed

- Settings page is reorganized.

### Fixed

- The episode detail page's job list no longer gets stuck showing a finished job as running with its elapsed time ticking up forever.

## [1.1.0] - 2026-09-03

### Added

- New "Max kept days" setting: expire processed audio a number of days after processing finished. Works alongside "Max kept episodes", an episode expires when it exceeds either limit.
- Download now recovers from a dead or rotated source URL: on a 4xx-ish failure it re-polls the source feed for the episode's current enclosure URL and retries once, instead of permanently failing episodes whose host uses expiring or dynamic-ad-insertion links.

### Changed

- The default "Max response tokens" setting is now 16384 (was 4096), to better accommodate reasoning models.

### Removed

- The "Max removed (%)" setting. The safety valve is still there, fixed at 50%.

### Fixed

- Auto-retry budget ("Max episode retries") is now tracked per pipeline step instead of per episode.
- With "Keep originals" enabled, the retention cleanup no longer deletes an episode's cached original while it's still queued, active, or failed (only from `processed`/`expired`/`skipped` episodes now) - it could otherwise delete a still-needed source file out from under a stuck episode, permanently losing it if the source URL later goes stale.
- Noisy third-party loggers are now kept at WARNING.
- On narrow phone widths, the mobile nav bar no longer clips the "System" tab off screen (it's now a fixed icon-only row, same as the other tabs).

## [1.0.0] - 2026-08-31

Initial version!
