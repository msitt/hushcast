import { useState } from "react";
import { api, type TestResult } from "../../api/client";
import { CheckField, NumField, SaveBar, Section, SelectField, TextField, testBadge, useSettingsForm } from "./shared";

const KEYS = [
  "transcription_provider",
  "transcription_base_url",
  "transcription_api_key",
  "transcription_model",
  "transcription_word_timestamps",
  "transcription_diarize",
  "transcription_max_upload_mb",
  "transcription_max_part_minutes",
  "transcription_timeout_s",
  "transcription_extra_params",
] as const;

interface ProviderInfo {
  label: string;
  // filled in when the provider is picked
  defaults: { base_url: string; model: string; max_upload_mb: number; max_part_minutes: number };
  baseUrlHint: string;
  modelHint: string;
  extraParamsHint: string;
  // the provider always returns word timings, so the toggle is hidden
  alwaysWordTimestamps: boolean;
}

// Keep in sync with PROVIDERS in backend/hushcast/transcription/registry.py.
const PROVIDERS: Record<string, ProviderInfo> = {
  openai: {
    label: "OpenAI-compatible server",
    defaults: { base_url: "", model: "", max_upload_mb: 24, max_part_minutes: 0 },
    baseUrlHint:
      "OpenAI-compatible transcription server, e.g. https://api.openai.com/v1, https://api.groq.com/openai/v1, or https://openrouter.ai/api/v1.",
    modelHint: "Model name the server expects, e.g. whisper-1 (OpenAI), whisper-large-v3 (groq), or large-v3 (whisperx).",
    extraParamsHint:
      "Merged into the transcription request, for provider-specific options like VAD chunk size, batch size, or hotwords. A nested object is sent as JSON.",
    alwaysWordTimestamps: false,
  },
  deepgram: {
    label: "Deepgram",
    defaults: { base_url: "https://api.deepgram.com/v1", model: "nova-3", max_upload_mb: 0, max_part_minutes: 0 },
    baseUrlHint: "Deepgram's API. Change it only for a self-hosted Deepgram or a proxy in front of it.",
    modelHint: "Deepgram model, e.g. nova-3.",
    extraParamsHint:
      'Added to the request as Deepgram options, e.g. {"keyterm": ["Brand name"], "language": "en"}. A list is sent as a repeated option.',
    alwaysWordTimestamps: true,
  },
  elevenlabs: {
    label: "ElevenLabs",
    defaults: { base_url: "https://api.elevenlabs.io/v1", model: "scribe_v3", max_upload_mb: 0, max_part_minutes: 0 },
    baseUrlHint: "ElevenLabs' API. Change it only for a proxy in front of it.",
    modelHint: "Scribe model, e.g. scribe_v3.",
    extraParamsHint:
      'Added to the request as ElevenLabs options, e.g. {"num_speakers": 2, "language_code": "en"}. Sound tags are on by default and give Hushcast music cues.',
    alwaysWordTimestamps: true,
  },
};

export function TranscriptionPage() {
  const { draft, set, save, saving, saved, jsonError, overrides } = useSettingsForm(KEYS);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<TestResult>();
  const provider = PROVIDERS[draft.transcription_provider as string] ?? PROVIDERS.openai;

  const runTest = async () => {
    setTesting(true);
    try {
      setTestResult(await api.testTranscription(overrides()));
    } catch (err) {
      setTestResult({ ok: false, message: err instanceof Error ? err.message : String(err) });
    } finally {
      setTesting(false);
    }
  };

  // Switching providers fills in the new provider's defaults and clears the
  // API key and extra params, so a key or option meant for one provider is
  // never sent to another.
  const pickProvider = (key: string, value: string | boolean) => {
    const next = PROVIDERS[value as string];
    if (!next || value === draft.transcription_provider) return;
    set(key, value);
    set("transcription_base_url", next.defaults.base_url);
    set("transcription_model", next.defaults.model);
    set("transcription_api_key", "");
    set("transcription_extra_params", "{}");
    set("transcription_max_upload_mb", String(next.defaults.max_upload_mb));
    set("transcription_max_part_minutes", String(next.defaults.max_part_minutes));
    setTestResult(undefined);
  };

  return (
    <form onSubmit={save}>
      <Section title="Transcription">
        <SelectField
          draft={draft}
          set={pickProvider}
          k="transcription_provider"
          label="Provider"
          options={Object.entries(PROVIDERS).map(([value, p]) => ({ value, label: p.label }))}
          hint="Changing the provider fills in its defaults and clears the API key and extra params."
        />
        <TextField draft={draft} set={set} k="transcription_base_url" label="Base URL"
          placeholder="https://api.example.com/v1"
          hint={provider.baseUrlHint} />
        <div className="form-row">
          <TextField draft={draft} set={set} k="transcription_api_key" label="API key" secret />
          <TextField draft={draft} set={set} k="transcription_model" label="Model" hint={provider.modelHint} />
        </div>
        <div className="form-row">
          {!provider.alwaysWordTimestamps && (
            <CheckField draft={draft} set={set} k="transcription_word_timestamps" label="Word timestamps"
              hint="Request per-word timing. When available, cut points are refined into pauses between words. Otherwise cuts snap to segment boundaries." />
          )}
          <CheckField draft={draft} set={set} k="transcription_diarize" label="Diarize speakers"
            hint="Label who is speaking, where the provider supports it. Helps the LLM spot inserted ads read by a voice not heard elsewhere." />
        </div>
        <div className="form-row">
          <NumField draft={draft} set={set} k="transcription_max_upload_mb" label="Max upload (MB)"
            hint="Size limit for transcription APIs. Set to 0 for no limit." />
          <NumField draft={draft} set={set} k="transcription_max_part_minutes" label="Max part length (min)"
            hint="Longer episodes are sent in parts of at most this length, for providers that time out on long audio. Set to 0 for no limit." />
          <NumField draft={draft} set={set} k="transcription_timeout_s" label="Timeout (s)"
            hint="Max wait for one transcription request." />
        </div>
        <label className="field">
          <span className="field-label">Extra params (JSON object)</span>
          <textarea
            className="mono"
            rows={4}
            value={draft.transcription_extra_params as string}
            onChange={(e) => set("transcription_extra_params", e.target.value)}
          />
          <span className="field-hint">{provider.extraParamsHint}</span>
        </label>
        {jsonError && <div className="inline-error">{jsonError}</div>}
        <div className="test-row">
          <button type="button" className="btn" disabled={testing} onClick={() => void runTest()}>
            {testing ? "Testing…" : "Test connection"}
          </button>
          {testBadge(testResult)}
        </div>
      </Section>
      <SaveBar saving={saving} saved={saved} />
    </form>
  );
}
