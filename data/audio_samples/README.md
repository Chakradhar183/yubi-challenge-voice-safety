# Audio samples

No recordings of real calls are included: real customer calls contain personal data,
and we did not have recordings whose licence allows redistribution.

- `sample_tone.wav` – a 2-second 440 Hz tone (generated with ffmpeg). It is a *valid*
  recording, useful for checking upload, validation, storage and playback. Whisper
  will return little or no speech for it.
- The automated tests use the fixtures in `tests/audio/fixtures/` (the same tone in WAV,
  MP3, M4A, OGG and FLAC) and a simulated Whisper, so they run offline.

To test real transcription, record yourself reading a short two-person script, e.g.:

```
Customer: Hi, I want to check my account balance.
Agent: Sure. Your balance is twelve thousand rupees.
```

save it as WAV/MP3, set `OPENAI_API_KEY`, and upload it on the dashboard's
"Test a Conversation → Audio" tab (or `POST /api/v1/audio/transcribe`). That script
should come back as `needs_review`: a balance stated with no identity verification.
