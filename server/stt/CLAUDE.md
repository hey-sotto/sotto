# server/stt guide

The speech-to-text services. Two things live here:

- `recognizer/`: the Mac recognizer service (Python, uv). Parakeet TDT 0.6B v2 int8 through
  sherpa-onnx, on loopback port 8001. This guide covers it.
- `Dockerfile`, `docker-entrypoint.sh`: the whisper.cpp server for the Linux container
  path and the fallback leg. See `README.md`.

Contracts: `docs/specs/audio.md` sections 4, 5, 12; design
`docs/superpowers/specs/2026-12-15-mac-stt-design.md` (sections 5.2, 5.3, 5.7, 5.8).
The orchestrator side (client, health check, fallback) is in
`server/orchestrator/CLAUDE.md`.

## Gate

```bash
cd server/stt/recognizer
uv sync --extra dev
uv run ruff format --check . && uv run ruff check . && uv run pytest
```

`tests/fixtures/phone-framed.opus` is the phone's `OggOpusWriter` output; `test_phone_framing.py` decodes it.

The tests need libopus (`apt-get install libopus0`, or `brew install opus` plus the
`SOTTO_RECOGNIZER_LIBOPUS` path on macOS, see "Finding libopus").

CI never fetches the 634 MB model. `tests/test_model_smoke.py` skips unless
`SOTTO_RECOGNIZER_TEST_MODEL_DIR` points at an extracted
`sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8` directory. Run it by hand after touching
`engine.py`. Measured on an M-series Mac: load 2.4 s cold, 49 ms decode of 1.6 s of
speech, about 1.7 GB peak resident.

## Request contract

`POST /v1/audio/transcriptions`, raw streamed body (mode A of `audio.md` 5.1). Closing the
body is the end of the utterance. There is no multipart path.

| Content-Type | Meaning |
|---|---|
| `audio/ogg; codecs=opus` | 16 kHz mono, 20 ms packets, Ogg pages. Format of record. |
| `audio/L16; rate=16000; channels=1` | Big-endian PCM16 (RFC 3551), `audio.md` 12.8. |
| anything else, or L16 with another rate or channel count | `415` |

Query parameters: `response_format` (`json` default, `verbose_json`, `text`; else `400`),
`model` and `language` (accepted, the reply names the loaded model and says `en`),
`prompt` (accepted, ignored, never logged).

`verbose_json` reply: `task`, `language`, `duration`, `text`, one `segments` entry for the
whole utterance (empty list when the text is empty), `model`, and
`x_sotto: {rtf, decode_ms, speculative}`. `json` is `{"text"}`; `text` is `text/plain`.

Errors are `{"error": {"message", "type", "code"}}`; `type` is `service_unavailable` for 503
(as `docs/specs/api.md` types it), `server_error` for other 5xx (`500 decode_failed`) and
`invalid_request_error` for 4xx:

| Status | Code | When |
|---|---|---|
| 413 | `audio_too_long` | audio passes `SOTTO_RECOGNIZER_MAX_AUDIO_S` (30 s), counting silence gaps |
| 503 | `libopus_unavailable` | libopus did not load (Ogg Opus requests only) |
| 422 | `undecodable_audio` | not Ogg Opus, bad head, stereo, a packet that will not decode |
| 422 | `audio_too_short` | under 100 ms |
| 503 | `model_not_loaded` | `Retry-After: 5`, checked before the body is read |
| 503 | `busy` | `Retry-After: 1`, more than `SOTTO_RECOGNIZER_QUEUE_DEPTH` (2) requests in flight |
| 499 | none | client left mid-body, nothing decoded, nothing returned |

`GET /health`: `200 {"status":"ok","model_loaded":true}`, else `503` with `loading` (or
`libopus_unavailable`). This
is the shape `OpenAiTranscriptionSttClient.health` already expects (200 only). `/health` is 200 only with the model loaded and
libopus ready, so a libopus-less Mac reports unavailable even though it could serve PCM16 (deliberate: a phone with an Opus
encoder would otherwise upload Opus and get 503).

Settings are the `SOTTO_RECOGNIZER_*` variables in `docs/specs/config-and-secrets.md`
section 4.4. Bind host is `127.0.0.1` and has no setting.

## How it works

- `ogg.py`: incremental page parser. Packets come out when their page completes; the last
  packet of a page carries its granule position. Bounded buffer.
- `opus.py`: libopus (BSD-3-Clause) through `ctypes`: `opus_decoder_create`, `opus_decode`,
  `opus_decoder_destroy`. One decoder per request, one packet at a time, 48 kHz mono int16.
  Packet length comes from the TOC byte, so the timeline needs no decode. Bounds: a packet
  over 61 200 bytes or 120 ms is `OpusDecodeError` before libopus sees it, output is a fixed
  5760-sample buffer, `close()` is idempotent and `__del__` calls it. No PCM leaves the
  process and no file is opened.
- `utterance.py`: the pure core. Timeline in samples. A page's packets are placed from its
  granule position (minus pre-skip), and any jump past what was decoded is filled with
  zeros, because DTX leaves no samples for silence. It queues a snapshot when the audio
  position is 300 ms past the last speech-bearing packet. A snapshot is valid at close
  only if no speech-bearing packet arrived after it (an epoch counter). Speech resuming
  makes it stale; the next pause takes a new one.
- `app.py`: the request loop reads the body as a stream. A wall-clock timer (300 ms after
  the last speech-bearing arrival) covers the live gap where nothing arrives. At close it
  returns the valid cached decode, else decodes the full buffer.
- One `ThreadPoolExecutor(1)` runs every decode, so decodes never overlap. Admission is a
  counter of in-flight requests, released in a `finally`.
- `engine.py`: `Engine` protocol plus `SherpaEngine`. sherpa-onnx resamples 48 kHz itself.
  Tests inject a fake engine; nothing else touches the model.

## Invariants (each has a test)

- Audio and text stay in memory. No file is opened for writing, no temp file API is used,
  nothing under the working or temp directory changes (`test_privacy.py`).
- Log lines carry counts, durations and timings only, never audio, transcript or prompt
  text. Do not log an exception message that could embed payload.
- uvicorn runs with `access_log=False` and `log_config=None`; the access line carries the
  query string. Do not turn it on.
- No network calls. Loopback bind only. Do not add a flag to bind elsewhere.
- A client that disconnects mid-body frees the buffer without decoding. Every exit before
  the body closes (disconnect, 422, 413, cancellation) cancels the speculative decode: a
  queued one never runs, a running one cannot be interrupted but nothing awaits it.
- The rule never cuts an utterance: it only caches a decode (`audio.md` 12.3).

## Traps

- Speech-bearing is `size > SOTTO_RECOGNIZER_DTX_UPDATE_BYTES (2)` AND decoded int16 RMS
  at least `SOTTO_RECOGNIZER_RMS_FLOOR (150)`. The specs say "and" too. With "or", an
  encoder that does not honor DTX sends 8 to 12 byte packets for silence and the rule
  would never fire. The AND form degrades to the RMS test, which is what the design says
  must work without DTX.
- A packet's size alone is never speech: a DTX update decodes through concealment and can
  carry energy.
- Opus output is 48 kHz whatever the encoder rate. Pre-skip samples are trimmed so the
  timeline matches granule minus pre-skip.
- `httpx.ASGITransport` does not run lifespan. Tests inject the engine; the real model
  loads in the lifespan on the worker thread, so `/health` is `503` while it loads.
- `Utterance.speculate_now` and the timeline path share one epoch marker; do not add a
  second one, or the same pause decodes twice.
- A speculative decode queued behind another request's decode waits its turn on the
  single worker. That is intended.

## Finding libopus

`opus.load_libopus` tries, in order: `SOTTO_RECOGNIZER_LIBOPUS` (a path; if set and it will
not load that is the error, no fallback), a `libopus.dylib` next to the frozen executable
(or in PyInstaller's `_MEIPASS`), then `ctypes.util.find_library("opus")`. Nothing loads:
`create_app` logs an error naming the setting and `/health` and Ogg Opus requests answer
`503 libopus_unavailable`; L16 requests still work. Never download a library at runtime.

- Trap: on macOS `find_library` does not search `/opt/homebrew/lib`. Dev and tests there
  run with `SOTTO_RECOGNIZER_LIBOPUS=/opt/homebrew/lib/libopus.dylib`. CI installs
  `libopus0` with apt and finds it on its own.

## Packaging notes for the Mac app issue

The service is PyInstaller friendly: one entry point (`python -m recognizer`), static
imports, no data files read from the package. It needs `sherpa_onnx` and `numpy`; there is
no codec package (PyAV is gone, its bundle linked GPL libx264 and libx265). The bundle must
carry `libopus.dylib` beside the executable: `mac-app/scripts/build-libopus.sh <dir>`
builds the pinned, sha256-checked opus release as an arm64 dylib with install name
`@loader_path/libopus.dylib` and writes `LICENSE-libopus.txt` (BSD-3, for the licenses
screen). Copy both next to the frozen executable, then codesign with the rest of the app.
The model is not in the bundle; the app sets `SOTTO_RECOGNIZER_MODEL_DIR` and supervises the
process as a launchd agent.

## Open gaps

- No multipart body (mode B). The orchestrator streams the raw body to it; multipart is buffered and
  only the whisper.cpp stack receives it.
- The phone encoder's DTX behavior is unverified on the device (design issue 6).
- Name biasing and word timestamps are not supported.
