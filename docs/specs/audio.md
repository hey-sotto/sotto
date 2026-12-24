# sotto Audio Streaming Contract

> Status: Living contract. This document is the single source of truth for the voice loop wire format between the sotto phone app, the Mac orchestrator, and the iroh sidecar. It changes by PR into the current phase integration branch. Treat every MUST / MUST NOT here as binding on any peer that uses the server-side audio path. When in doubt, the side that diverges from this file is wrong.

> Canonical architecture: sotto's shipped voice path is **on-device**. The phone runs streaming STT and TTS locally (sherpa-onnx), shows live words from its own model, and sends the turn to the Mac as text over the ordinary chat endpoint. That path is canonical because it is materially faster and works fully offline. This document specifies the **optional server-side audio path**: the Opus uplink, Mac STT, the streaming Kokoro downlink, and the fused `/v1/voice/turn`. Section 12 specifies the one use the phone makes of it: when the Mac runs the optional recognizer service, the phone also uploads the capture's audio and takes the Mac's text as the final text. The Kokoro downlink and the fused turn have no phone client today, and the phone is NOT required to implement them. Every "both sides MUST" below binds a peer that opts into the server audio path; the on-device phone is exempt except for the section 12 upload, which binds it.

Contract version: `1`. Every request and response in this spec carries the header `X-Sotto-Contract: 1`. A peer that receives a contract version it does not implement MUST fail closed with `426 Upgrade Required` and MUST NOT guess.

The normative constants in this document (the contract version, the uplink and downlink formats, the response formats and media types, the endpointing bounds, the voice-turn SSE events and order, the endpoint paths, and the error codes and their HTTP statuses) also live as a single machine-readable source of truth in `server/orchestrator/src/orchestrator/audio_contract.py`, rendered to a language-neutral copy at [`audio-contract.json`](audio-contract.json) that the app pins to. A test locks the JSON to the module, and the orchestrator's audio endpoints consume the module rather than re-declaring the literals, so the two sides cannot drift. This prose stays the human-readable design; the module and the JSON are the exact values.

## 0. Scope and audience

This spec covers the audio path of one conversational turn: phone microphone to Mac (uplink), reasoning, and Mac to phone speaker (downlink). It is written so that two independent teams, one building the Kotlin/Swift client side and one building the Python orchestrator side, produce code that interoperates on first connection without a meeting.

In scope:

- Uplink codec, sample rate, channels, framing, and the endpointing/VAD boundary.
- Downlink container, codec, and streaming semantics so playback starts on the first sentence.
- Where audio rides: HTTP over the iroh tunnel versus a bespoke stream.
- The STT request and response shapes.
- The TTS request and response shapes.
- The fused voice-turn endpoint that the live loop actually uses, plus the composable primitives behind it.

Out of scope (owned by sibling specs): the LLM prompt format beyond the plain-speech constraint, tool-call execution on the device, the `ChatStore` schema and migrations, and the iroh relay deployment. Those are referenced where the audio path touches them but not redesigned here.

## 1. Locked context this contract is built on

These are decided elsewhere and are not reopened here. They shape the contract, so they are restated:

- Transport is iroh: peer-to-peer QUIC, dial the Mac by its public key (the iroh `EndpointId`), with a self-hostable relay as fallback. Not Tailscale, not Mullvad, not a system VPN. iroh 1.0 shipped June 15, 2026 with wire-protocol stability, so the QUIC behavior below is stable to build on.
- iroh is bound once, in Rust, as a small sidecar daemon that exposes a local socket. The Python orchestrator, the Kotlin app, and the Swift mac-app all talk to the sidecar. There is no per-language iroh FFI. Everything in this spec that says "over the tunnel" means "to the local sidecar socket, which the sidecar forwards over a single iroh QUIC connection to the peer."
- Auth is an iroh peer public-key allowlist held on the Mac. The application-layer identity is the peer key. There are no bearer tokens, because there is no public network surface to defend: the Mac answers only allowlisted iroh peers and exposes no internet-facing port. Audio requests therefore carry no `Authorization` header. The transport already proved who is calling.
- The turn transcript and the assistant reply are persisted through the existing `ChatStore` interface (`server/orchestrator/src/orchestrator/store.py`), SQLite by default and Postgres in the container variant. This spec defines what text gets written, not how it is stored.
- Model tags (Gemma 4, Parakeet) are not yet confirmed as real pullable tags. This contract names the model in a string field but does not depend on any specific tag string existing. Acquisition and verification of tags is a human task; the contract works with placeholder tags.

## 2. Transport placement: where audio rides

Decision: audio rides ordinary HTTP request and response bodies on the OpenAI-compatible `/v1/audio/*` surface, carried over the iroh tunnel by the sidecar. sotto does NOT define a bespoke binary audio framing protocol on raw iroh streams, and it does NOT base64-embed audio inside JSON.

Why HTTP over the tunnel rather than a custom stream:

- The sidecar already gives us multiplexed, encrypted, ordered, low-latency byte streams. iroh's own guidance is to open one bidirectional stream and use the send/receive pair like a TCP socket. The sidecar does exactly that: it maps each local HTTP connection to one iroh `bi` stream over the single QUIC connection to the Mac. HTTP/QUIC multiplexing means a turn can hold several concurrent streams (uplink audio, downlink audio, control events) with no head-of-line blocking between them, for free. Inventing a second framing layer on top would duplicate what QUIC already does.
- Keeping the OpenAI shape (`/v1/audio/transcriptions`, `/v1/audio/speech`, `/v1/chat/completions`) means the text chatbot, automated tests, and any third-party tool can hit the same endpoints with a stock OpenAI SDK. The orchestrator today already exposes `/v1/chat/completions` (`server/orchestrator/src/orchestrator/main.py`); audio extends the same surface.
- Base64 in JSON inflates payloads by about 33 percent and forces buffering a whole field before decode, which kills the first-audio latency target. So audio is always a raw binary body, never a JSON string.

What rides where, concretely:

| Channel | Direction | Endpoint | Body / content type | Streaming |
| --- | --- | --- | --- | --- |
| Mic audio | phone to Mac | `POST /v1/audio/transcriptions` and `POST /v1/voice/turn` | `audio/ogg; codecs=opus`, chunked request body | yes, live as captured |
| Transcript and reasoning events | Mac to phone | `POST /v1/voice/turn` response, or `POST /v1/chat/completions` | `text/event-stream` (SSE) | yes |
| TTS audio | Mac to phone | `GET /v1/voice/turn/{turn_id}/audio` and `POST /v1/audio/speech` | `audio/ogg; codecs=opus`, chunked response body | yes, sentence by sentence |

The server-side voice loop uses `/v1/voice/turn` (section 7), which fuses STT, reasoning, and TTS server-side so the sentence-by-sentence TTS trick works without the phone round-tripping each sentence. Per the canonical-architecture note above, this is the optional path: sotto's phone runs STT and TTS on-device and does not drive it today. The three `/v1/*` primitives (sections 5, 6, and the existing chat endpoint) are the composable building blocks used by the text chatbot, by tests, and by any peer that opts into server-side audio. The orchestrator MUST implement these; a client is not required to. JSON control and binary audio always travel on separate concurrent HTTP requests, never interleaved in one body.

### 2.1 The sidecar local socket

The sidecar listens on `127.0.0.1:8787` (HTTP/1.1, keep-alive) on every host. This is the only address app and orchestrator code ever dial for remote traffic. Configuration:

- Phone and mac-app sidecars are configured with the Mac's iroh `EndpointId` (public key) as the dial target plus an optional relay URL. The sidecar opens the QUIC connection on first request and reuses it.
- The Mac sidecar holds the peer allowlist (a set of `EndpointId`s). It rejects QUIC connections from any key not on the list before a single HTTP byte is read, and forwards accepted connections to the orchestrator at `127.0.0.1:8000`.
- ALPN for the sotto HTTP tunnel is the literal string `sotto/http/1`. Both sidecars MUST negotiate this ALPN. A future raw-audio fast path, if ever added, would take a different ALPN and a new spec section; it does not exist today.
- The sidecar adds two headers to every forwarded request so the orchestrator knows who is calling without parsing TLS: `X-Sotto-Peer: <z-base-32 EndpointId>` and `X-Sotto-Transport: iroh-direct | iroh-relay`. The orchestrator MUST treat `X-Sotto-Peer` as authoritative identity and MUST reject any inbound request on `127.0.0.1:8000` that lacks it (defense in depth: only the sidecar should reach the orchestrator).

The contract above the socket is plain HTTP. A developer can therefore run the orchestrator and a client against `127.0.0.1:8000` directly, with no sidecar, for local testing, by injecting a fake `X-Sotto-Peer`.

## 3. Audio format: the wire codec

### 3.1 Uplink (phone microphone to Mac)

Recommendation: Opus, in an Ogg container, mono, 16 kHz, 20 ms frames, VBR with DTX.

| Parameter | Value | Notes |
| --- | --- | --- |
| Codec | Opus (RFC 6716) | Required. No AAC or MP3 on the uplink. The one documented PCM exception is the 16 kHz PCM16 fallback of the Mac-assisted dictation path (section 12.8). |
| Container | Ogg (`audio/ogg; codecs=opus`) | Self-describing: the `OpusHead` page carries sample rate and channel count, so the decoder needs no side channel. |
| Sample rate | 16000 Hz | Encoder input rate. ASR (Parakeet TDT 0.6B v2, Whisper) operates at 16 kHz; capturing and encoding at 16 kHz avoids a resample round trip and a wasted octave of bandwidth. The Opus `OpusHead` `input_sample_rate` field MUST be set to 16000. |
| Channels | 1 (mono) | A single far-field or handset mic. Stereo is forbidden on the uplink. |
| Application mode | `OPUS_APPLICATION_VOIP` | Speech-tuned, biases toward intelligibility. |
| Frame size | 20 ms | 320 samples at 16 kHz per frame. Good latency-to-overhead balance; do not use 60 ms (adds latency) or 2.5 ms (adds overhead). |
| Bitrate | 24 kbps target, VBR | Wideband speech is transparent for ASR at 16 to 24 kbps. 24 kbps gives headroom for noisy capture. |
| DTX | on | Discontinuous transmission drops near-silent frames, which trims relay-path bandwidth and dovetails with client VAD. |
| FEC (in-band) | on | In-band forward error correction makes the relay path robust to single-packet loss without retransmit latency. |
| Complexity | 10 on a phone with power budget, 5 acceptable on battery saver | Encoder-side only; does not affect the wire format. |

Why Opus over the alternatives:

- Versus raw PCM. 16 kHz mono PCM16 is 256 kbps. Opus at 24 kbps is roughly a tenth of that. Over the iroh relay fallback (a remote path), that difference is the gap between a snappy turn and a stuttering one. PCM also has no built-in framing or packet-loss concealment.
- Versus AAC. AAC carries higher algorithmic delay and patent-licensing baggage. sotto is open source and self-hosted; a royalty-free IETF standard is the right default. Opus also concealment-handles loss better at low bitrate.
- Versus Speex or MP3. Opus supersedes Speex and beats MP3 at every speech bitrate. There is no reason to pick either in 2026.
- Practical fit. Android exposes a hardware or platform Opus encoder via `MediaCodec`, and the Mac decodes with libopus or ffmpeg. Both sides already have first-class Opus.

### 3.2 Downlink (Mac TTS to phone speaker)

Recommendation: Opus, in an Ogg container, mono, 24 kHz, 20 ms frames, VBR.

| Parameter | Value | Notes |
| --- | --- | --- |
| Codec | Opus | Required. |
| Container | Ogg (`audio/ogg; codecs=opus`) | Streamed as Ogg pages; the first two pages (`OpusHead`, `OpusTags`) arrive before any audio so the decoder configures immediately. |
| Sample rate | 24000 Hz | Kokoro renders natively at 24 kHz. Encoding at the model's native rate avoids resampling artifacts. `OpusHead.input_sample_rate` = 24000. |
| Channels | 1 (mono) | TTS is a single voice. |
| Application mode | `OPUS_APPLICATION_AUDIO` | Slightly favors timbre quality for the synthesized voice. |
| Frame size | 20 ms | Matches the uplink and keeps the playback jitter buffer simple. |
| Bitrate | 32 kbps target, VBR | Synthetic speech at 24 kHz is clean and pleasant at 32 kbps. |

Why the same codec both ways: one decoder and one encoder implementation per platform, one framing to test, one set of bugs. The only deliberate differences are sample rate (16 kHz in for ASR, 24 kHz out for Kokoro) and application mode.

### 3.3 Negotiation and fallback

The formats above are the mandatory baseline; both sides MUST support them. A client MAY request a different downlink `response_format` (see section 6) for debugging, such as `pcm` for a raw 24 kHz mono signed-16-bit-LE stream, or `wav`. The server MUST support `opus`, `pcm`, and `wav` on the downlink. The uplink accepts only `audio/ogg; codecs=opus`; a client that sends anything else gets `415 Unsupported Media Type`.

## 4. The endpointing and VAD boundary

Decision: the phone owns voice activity detection and endpointing. The Mac never decides when the user stopped talking. The boundary between "still listening" and "utterance complete" is expressed on the wire as the end of the uplink request body.

Rationale: the phone has the raw microphone, the lowest-latency view of the audio, and the user's on-device context (screen on, button held, headset state). Round-tripping VAD to the Mac would add a network leg to every silence decision. Parakeet TDT 0.6B v2 (English) is a batch recognizer that predicts a whole utterance at once, so it does not need a streaming endpoint detector on the server; it needs a clean, complete utterance delimited by the client.

Client endpointing rules (normative):

1. On wake or push-to-talk, the client opens the uplink request body and begins streaming Opus frames immediately.
2. The client MUST prepend a pre-roll of 300 ms of captured audio that precedes detected speech onset, so the first phoneme is never clipped. Maintain a rolling 300 ms ring buffer before VAD fires.
3. The client runs an on-device VAD (Silero VAD or WebRTC VAD recommended; the choice is the client's, the behavior is fixed). Speech onset opens the active window; the model is informed nothing, frames simply flow.
4. End of utterance is declared after a continuous trailing-silence window with no detected speech. Default threshold 600 ms, configurable in the range 300 to 1200 ms. The design's roughly 300 ms latency tail corresponds to a client tuned to the low end for short commands; 600 ms is the safe default for dictation. The client MUST send the trailing silence frames it observed up to the moment of the endpoint decision (DTX will compress them), then close the request body. Closing the body is the end-of-utterance signal. There is no separate "done" message.
5. Hard caps: maximum utterance 30 s (the client closes the body and the server transcribes whatever arrived); minimum 200 ms of speech (shorter is discarded client-side as a false trigger, no request sent).
6. Barge-in: while TTS is playing, the client keeps VAD live. On a confident speech onset the client SHOULD abort the in-flight downlink (close the audio `GET`, section 7) and start a new turn. Full-duplex overlap is out of scope for contract version 1; the loop is turn-based, and barge-in is modeled as "cancel current turn, begin next."

Server side: the server reads the uplink body until EOF, decodes the Ogg/Opus stream, and runs STT on the complete PCM. The server MUST NOT impose its own silence-based endpointing on the uplink. The server MAY enforce the 30 s cap defensively and MAY reject a body that decodes to less than 100 ms of audio with `422 Unprocessable Entity`.

## 5. STT: the speech-to-text primitive

`POST /v1/audio/transcriptions`. OpenAI-compatible, extended for live streaming uplink. This is the composable primitive; the fused voice turn (section 7) uses the same decode and model path internally.

### 5.1 Request

Two body modes, selected by `Content-Type`:

Mode A, live streaming (the voice loop default):

- `Content-Type: audio/ogg; codecs=opus`
- Body: the raw Ogg/Opus stream, sent chunked as captured (section 3.1, section 4).
- Parameters ride as query string because the body is the audio: `?model=<tag>&language=en&response_format=verbose_json&prompt=<optional biasing text>`.

Mode B, multipart (OpenAI SDK compatibility, tests, file replay):

- `Content-Type: multipart/form-data`
- Fields: `file` (the Ogg/Opus or WAV audio), `model`, `language`, `response_format`, optional `prompt`, optional `temperature`.

Field semantics:

| Field | Type | Default | Meaning |
| --- | --- | --- | --- |
| `model` | string | server default | STT model tag. Placeholder-safe; the server maps it to the loaded model and MAY ignore unknown tags in favor of its default, returning the resolved name in the response. |
| `language` | string (ISO 639-1) | `en` | Source language hint. |
| `response_format` | enum | `json` | One of `json`, `verbose_json`, `text`. The voice loop uses `verbose_json`. |
| `prompt` | string | empty | Optional biasing context (names, jargon) to steer recognition. |
| `temperature` | number | 0 | Sampling temperature for the recognizer. |

### 5.2 Response

`200 OK`, `application/json`. With `response_format=verbose_json` the body is:

```json
{
  "task": "transcribe",
  "language": "en",
  "duration": 2.34,
  "text": "set a timer for ten minutes",
  "segments": [
    {
      "id": 0,
      "seek": 0,
      "start": 0.18,
      "end": 2.34,
      "text": "set a timer for ten minutes",
      "avg_logprob": -0.21,
      "no_speech_prob": 0.01,
      "compression_ratio": 1.04
    }
  ],
  "model": "parakeet-tdt-0.6b-v2",
  "x_sotto": { "rtf": 0.06, "decode_ms": 142, "speculative": false, "forward_ms": 168 }
}
```

Rules:

- `text` is the only field a minimal client must read. `segments` carries per-segment timing; `words` is omitted unless the request asked for word granularity (Parakeet batch mode does not emit word timestamps by default, so the field is absent rather than empty).
- `model` echoes the resolved model name (important because the requested tag is placeholder-safe and may differ).
- `x_sotto` is a sotto-namespaced diagnostics object: `rtf` is the real-time factor, `decode_ms` is the recognizer's decode time (wall clock when it reports none), `speculative` is true when the Mac recognizer answered from its cached decode (section 12.3, absent when not reported) and `forward_ms` is the orchestrator's own time from forwarding the body to the recognizer's reply (absent on a buffered request that never reached a recognizer). All are content-free numbers. Clients MUST ignore unknown keys under `x_sotto` and MUST NOT depend on it for correctness.
- `with response_format=text`, the body is `text/plain` with just the transcript and no JSON.

Errors: `415` wrong uplink content type, `422` undecodable or too-short audio, `503` model not loaded (with `Retry-After`).

## 6. TTS: the text-to-speech primitive

`POST /v1/audio/speech`. OpenAI-compatible, streaming. This is the primitive Kokoro-FastAPI already speaks; the orchestrator either proxies Kokoro-FastAPI or reimplements this shape.

### 6.1 Request

`Content-Type: application/json`:

```json
{
  "model": "kokoro",
  "input": "Your ten minute timer is set.",
  "voice": "af_heart",
  "response_format": "opus",
  "speed": 1.0,
  "stream": true,
  "sample_rate": 24000
}
```

| Field | Type | Default | Meaning |
| --- | --- | --- | --- |
| `model` | string | server default | TTS model tag, placeholder-safe. |
| `input` | string | required | Text to speak. The orchestrator MUST send plain speech only, no markdown, per the design's spoken-output rule. The TTS service treats `input` literally. |
| `voice` | string | server default | Voice id. |
| `response_format` | enum | `opus` | One of `opus`, `pcm`, `wav`, `flac`. `opus` returns Ogg/Opus per section 3.2. `pcm` returns headerless signed-16-bit-LE mono at `sample_rate`. |
| `speed` | number | 1.0 | Playback rate multiplier, 0.5 to 2.0. |
| `stream` | bool | true | When true, the response is chunked and audio bytes flush as synthesized. The voice loop always sets true. |
| `sample_rate` | int | 24000 | Output rate. Kokoro is native 24 kHz; other values force a resample. |

### 6.2 Response

`200 OK`, `Content-Type: audio/ogg; codecs=opus` (or `audio/pcm`, `audio/wav` per `response_format`), `Transfer-Encoding: chunked`.

Streaming semantics (normative, this is the latency-defining behavior):

- The server MUST flush the `OpusHead` and `OpusTags` Ogg pages first, before any audio, so the client can configure its decoder and AudioTrack immediately.
- The server MUST flush audio in chunks no larger than one synthesized sentence and SHOULD flush approximately every 20 to 250 ms of audio so the client can begin playback on the first chunk. The client MUST start playback as soon as it has decoded the first audio frame plus a small jitter buffer (40 to 60 ms, 2 to 3 frames), not wait for the body to complete.
- The response ends when the body closes. There is no trailer.

This primitive synthesizes a single fixed `input` string. The sentence-by-sentence trick across a live LLM stream is the orchestrator's job and is exposed through the fused endpoint in section 7, which pipes LLM tokens into this TTS path one sentence at a time and concatenates the resulting Opus pages into one continuous downlink.

## 7. The fused voice turn (the live loop)

`/v1/voice/turn` is the endpoint the phone uses for an actual spoken turn. It exists because the perceived-latency win comes from co-locating STT, the LLM, and TTS on the Mac so the first sentence can be spoken while the model is still generating. Splitting that across phone round-trips would reintroduce the latency the design exists to remove.

A turn uses two concurrent HTTP requests over the tunnel, correlated by a client-minted turn id. The client generates a UUIDv4 `turn_id` and opens both requests immediately and concurrently:

1. Audio downlink, opened first: `GET /v1/voice/turn/{turn_id}/audio`. The server holds this open and starts sending Ogg/Opus (section 3.2, section 6.2 streaming rules) as soon as the first TTS sentence is ready.
2. Turn drive plus control, opened second: `POST /v1/voice/turn?turn_id={turn_id}`. The request body is the live uplink Opus stream (section 3.1, section 4). The response is an SSE event stream (`text/event-stream`) carrying transcript, assistant text deltas, tool calls, and audio timing markers, but never audio bytes.

Why two streams instead of one multiplexed body: JSON events and binary audio have different consumers on the phone (the UI thread renders text and tool prompts; the audio thread feeds AudioTrack). Two HTTP requests map to two iroh `bi` streams with independent flow control, so a slow UI never stalls audio and a paused audio buffer never stalls the transcript. The client-minted id lets both open at once with no serialization. A server that receives the `POST` for a `turn_id` whose audio `GET` has not arrived within 2 s MUST abort the turn with `409 Conflict`.

### 7.1 Headers

Both requests carry `X-Sotto-Contract: 1`. The `POST` carries `Content-Type: audio/ogg; codecs=opus`. The `GET` sends `Accept: audio/ogg`. Optional turn parameters ride as query string on the `POST`: `?turn_id=...&project_id=...&chat_id=...&stt_model=...&llm_model=...&tts_model=...&voice=...`. `project_id` and `chat_id` select the conversation the turn is appended to via `ChatStore`; if omitted the server uses or creates the caller's default chat.

### 7.2 The SSE event stream (POST response)

`Content-Type: text/event-stream`. Each event is a named SSE event with a JSON `data` payload. Event order within a turn is fixed: exactly one `transcript`, then zero or more `text.delta` and `tool.call` interleaved, then zero or more `audio.mark`, then exactly one `done`. The stream terminates with the SSE sentinel `data: [DONE]`.

Event types:

| Event | When | Payload |
| --- | --- | --- |
| `transcript` | once, right after STT completes on the uplink EOF | `{ "text": "...", "language": "en", "duration": 2.34 }` |
| `text.delta` | repeatedly, as the LLM streams | `{ "delta": "Your ten " }` |
| `tool.call` | when the LLM emits a tool call | `{ "id": "call_1", "name": "set_timer", "arguments": { "minutes": 10 } }` |
| `audio.mark` | when a sentence is handed to TTS, lets the UI sync captions to speech | `{ "sentence_index": 0, "char_start": 0, "char_end": 28, "audio_ms_offset": 0 }` |
| `error` | on failure at any point | `{ "code": "stt_failed", "message": "..." }` |
| `done` | once, at the end | `{ "finish_reason": "stop", "assistant_text": "Your ten minute timer is set.", "chat_id": "..." }` |

The full assistant text is repeated in `done.assistant_text` so a client that missed deltas still has the canonical reply. The orchestrator writes the user transcript and the assistant reply to `ChatStore` before emitting `done`.

Tool calls: when a `tool.call` event arrives, the phone executes the device action (SMS, alarm, intent, Shizuku) and the result does not flow back through this turn. Contract version 1 treats device tools as fire-and-acknowledge: the spoken reply is generated assuming the action will succeed, matching the turn-based design. Tool results that must influence the reply require a follow-up turn. This keeps the audio contract free of a tool-result upload leg.

### 7.3 The audio stream (GET response)

`Content-Type: audio/ogg; codecs=opus`, chunked, following section 6.2 streaming rules exactly. The first audio is the first synthesized sentence. If the turn produces no speech (pure tool action with no spoken confirmation), the server still sends `OpusHead`/`OpusTags` then closes the body, and the SSE `done` carries the explanation. If the client closes this `GET` early (barge-in, section 4), the server MUST stop synthesis and abort the turn.

### 7.4 Degraded fallback

If `/v1/voice/turn` returns `404` or `501` (older orchestrator), the client falls back to the three primitives in sequence: `POST /v1/audio/transcriptions` (get transcript), `POST /v1/chat/completions` with `stream=true` (get reply text via SSE), then `POST /v1/audio/speech` with `stream=true` per sentence. This loses cross-stage pipelining and is slower, but it is correct and uses only OpenAI-standard endpoints. Both sides MUST implement this fallback.

## 8. End-to-end example transcript

A complete short turn, "set a timer for ten minutes", over the tunnel. Times are illustrative, measured from utterance end.

Phone opens the audio downlink:

```
GET /v1/voice/turn/6f1d.../audio HTTP/1.1
Host: 127.0.0.1:8787
Accept: audio/ogg
X-Sotto-Contract: 1
```

Phone opens the turn drive and streams mic Opus as the user speaks:

```
POST /v1/voice/turn?turn_id=6f1d...&project_id=home&chat_id=default HTTP/1.1
Host: 127.0.0.1:8787
Content-Type: audio/ogg; codecs=opus
Transfer-Encoding: chunked
X-Sotto-Contract: 1

<Ogg/Opus pages, 16 kHz mono 20 ms frames, streamed live;
 phone VAD sees 600 ms trailing silence and closes the body>
```

Sidecar forwards both over one iroh QUIC connection (ALPN `sotto/http/1`), adding `X-Sotto-Peer` and `X-Sotto-Transport: iroh-direct`.

SSE response on the POST:

```
event: transcript
data: {"text":"set a timer for ten minutes","language":"en","duration":1.9}

event: tool.call
data: {"id":"call_1","name":"set_timer","arguments":{"minutes":10}}

event: text.delta
data: {"delta":"Your ten "}

event: text.delta
data: {"delta":"minute timer is set."}

event: audio.mark
data: {"sentence_index":0,"char_start":0,"char_end":28,"audio_ms_offset":0}

event: done
data: {"finish_reason":"stop","assistant_text":"Your ten minute timer is set.","chat_id":"default"}

data: [DONE]
```

Audio response on the GET (starts at roughly t+0.5 s, before the SSE `done`):

```
HTTP/1.1 200 OK
Content-Type: audio/ogg; codecs=opus
Transfer-Encoding: chunked

<OpusHead page, OpusTags page>
<Opus audio pages, 24 kHz mono, flushed per sentence; phone begins
 playback after the first ~60 ms is buffered>
```

The phone speaks "Your ten minute timer is set." while it fires the local `set_timer` action. Perceived first audio lands inside the 1.5 to 2.5 s budget for a short command.

## 9. Conformance checklist

Both implementations MUST pass a shared conformance suite before merge to a phase integration branch. The suite asserts:

1. Uplink decodes as Ogg/Opus, 16 kHz, mono; non-Opus uplink yields `415`.
2. Closing the uplink body triggers STT with no server-side endpointing; a body under 100 ms yields `422`.
3. `/v1/audio/transcriptions` returns the section 5.2 `verbose_json` shape; `model` echoes the resolved tag.
4. `/v1/audio/speech` with `stream=true` flushes `OpusHead`/`OpusTags` before audio and flushes the first audio chunk before synthesis completes (measured: first byte well before last byte).
5. `/v1/voice/turn` emits events in the fixed order, repeats the full reply in `done.assistant_text`, and persists user and assistant turns to `ChatStore`.
6. The two-stream turn correlates by client-minted `turn_id`; a `POST` with no matching `GET` within 2 s yields `409`.
7. Closing the audio `GET` early aborts synthesis (barge-in).
8. Contract version mismatch yields `426`; a request reaching the orchestrator without `X-Sotto-Peer` is rejected.
9. The degraded three-primitive fallback produces an audibly identical result to the fused turn.

A turn fixture (a recorded Ogg/Opus utterance plus the expected transcript and event sequence) lives beside the suite so the client team and server team test against the same bytes. Per the checkpoint policy, each issue PRs into the current phase integration branch and auto-merges on a green gate that includes this suite; one final PR per milestone lands on `main`.

## 10. Open questions (tracked, not blocking)

- Full-duplex barge-in with server-side interruption detection, deferred past contract version 1.
- Tool results that must shape the spoken reply within a single turn (currently a follow-up turn).
- Word-level timestamps from the STT path once a streaming-capable recognizer (Moonshine) replaces batch Parakeet. A Mac-side streaming recognizer is not planned (section 12 uses the phone's own live partials).
- A possible raw-audio iroh fast path under a distinct ALPN if HTTP framing overhead ever shows up in profiling. Not justified today.

## 11. On-device recognition bias (the shipped phone path)

This section binds the phone only; it is not part of the server audio contract. The phone's streaming recognizer (sherpa-onnx 1.13.3, the `sherpa-onnx-streaming-zipformer-en-2023-06-21` transducer in `assets/stt-en`) is biased toward commands and contact names (issue #450), because greedy decoding with no hints heard "text Mom that I'm on my way home" as "textman that I'm on my way home". Measured on 462 synthesized clips, "command and name both right" went from 27% (greedy) to 89% with the hotword settings below, and the hotwords never turned a non-command into a command. That measurement covers the hotwords only; the correction below is held to it by its own rules and tests.

- **Decoder.** `decodingMethod = "modified_beam_search"`, `maxActivePaths = 8`, `hotwordsScore = 2.0` (3.0 was slightly more accurate and doubled the harmless insertions), and on the model config `modelingUnit = "bpe"` with `bpeVocab = "stt-en/bpe.vocab"`. Without the vocabulary the phone falls back to greedy search and passes no hotwords (`SttDecoding`).
- **The vocabulary.** `scripts/fetch-sherpa-models.sh` generates `stt-en/bpe.vocab` from the model's own Apache-2.0 `bpe.model` (the icefall training repo) with the logic of sherpa-onnx's `export_bpe_vocab.py`, and pins the sha256 of both files. `case-en/bpe.vocab` belongs to the truecasing model and is a different vocabulary.
- **Per-capture hotwords.** Every capture creates its stream with `createStream(hotwords)`, rebuilt from the contact book at that moment, so a contact change needs no model reload. The list is `SET A TIMER`, `SET AN ALARM`, `REMIND ME`, then `TEXT <NAME>`, `CALL <NAME>` and `SEND A MESSAGE TO <NAME>` for each selected contact, `/`-separated. A contact saved as two or more words gets its full name only, never a first-name phrase: sherpa pays a phrase's bonus out when it completes, so `TEXT JANE` switches `TEXT JANE DOE` off. One-word phrases come only from one-word contacts and nicknames, and one that is a prefix of another included name (`MO` against `MOM`) is dropped. Names are never boosted bare (a bare `SARAH` turned "set a timer" into "SARAH TIMER").
- **Contact selection.** With `READ_CONTACTS` only (never `READ_CALL_LOG` or `READ_SMS`): contacts with a phone number, all of them when there are 50 or fewer, otherwise ranked and capped at 50: starred (by pinned position), then contacts with a nickname or named in a relation row, then contacts sotto itself has texted or called. That last signal is a local count on the phone (`ContactHistoryStore`, keyed by lookup key, never sent to the Mac), recorded only after a `send_sms` or `place_call` actually ran, and cleared by "Erase everything". Without `READ_CONTACTS` the list is the command phrases only. Relation rows are read from other contacts' cards only: the query does not include the owner's own "Me" profile, where relation rows usually live, so relations saved there do not count.
- **Slot-only name correction.** The final transcript (never a partial) is corrected before it is sent, against the whole contact book, and only ever one word changes. After an exact `TEXT`, `CALL` or `SEND A MESSAGE TO`, the slot's first word may be rewritten to a one-word name (a one-word contact, a one-word nickname, or the first name of a longer name) when it is within 0.34 of it by the mean of the Metaphone and spelling distances, has at least 3 letters, is not a pronoun or filler word, and no rival within 0.1 (or a same-sounding name) names a different person. So `TEXT MUM` becomes `TEXT MOM`, `CALL MOHAMED` becomes `CALL MOHAMMED`, and `TEXT TOMMY HOW ARE YOU` becomes `TEXT TOM HOW ARE YOU`, after which the resolver asks when two Toms exist. A slot whose first word is exactly the first word of a saved name or nickname is never corrected (a contact saved as "Tommy Lee" keeps `TOMMY`). A two-word span is never rewritten: matching two words let a first name plus the first word of the message ("TEXT BEN CAN YOU" with two Bens) bind a surname nobody said, so a misheard surname (`CALL JOHN SMYTH`) is left as heard and comes back as not found. A first word that fuses the command with a name (`TEXTMAN`) is scored whole against `TEXT<name>` or `CALL<name>` under the same rules; a fused `CALL` must also have the rest of the word alone within 0.34 of the name, so a surname such as Callahan or Callaway never becomes a call command (and `CALLMAN` is not corrected, while `CALLMUM` is). A fused word later in the sentence, or an English word such as `TEXTBOOK`, is never touched. A failure in the correction keeps the uncorrected transcript. The `send_sms` and `place_call` confirmation names the resolved contact, so a wrong rewrite is caught before anything is sent.
- **Raw transcript field.** `DictationState.rawFull` carries the transcript after `SpeechBias.correct` and before punctuation and truecasing, beside `finalText`. Only the fast-path matcher reads it (the zipformer writes numbers as words, which the grammar expects); the voice loop passes it on the send intent, and nothing else uses it.
- **Confirmation captures.** The spoken yes or no to a `send_sms` or `place_call` confirmation is captured with no bias at all (`start(contactBias = false)`): it needs no command phrases, reads no contact book, and is never corrected. Each biased capture logs how long the bias took to build and how many contacts it read, never a name.
- **Three native traps.** Hotwords must be uppercase (the vocabulary is uppercase and a lowercase phrase is silently ignored), so names are uppercased with accents folded (`JOSÉ` becomes `JOSE`). `modelingUnit` must be `"bpe"`: the Kotlin default `""` makes sherpa call `SHERPA_ONNX_EXIT` on the first hotword, killing the app. And a hotword string must never be passed under greedy search, where sherpa dereferences a null BPE encoder.

The wake word (openWakeWord) is a separate engine and is not biased.

## 12. Mac-assisted dictation (the phone-driven server path)

This section binds the optional server transcription path of section 5 as the phone uses it for dictation. It is driven by the phone: the phone opens the upload, decides when the utterance ends, and decides which text wins. The Mac never starts a capture and never endpoints. The design and measurements are in `docs/superpowers/specs/2026-12-15-mac-stt-design.md`. The recognizer is Parakeet TDT 0.6B v2 (English). The Mac-side service is opt-in in the Mac app; once a Mac runs it, the phone uses it by default and the owner can turn it off in the phone's Settings (`docs/privacy.html`).

### 12.1 Hybrid flow

The phone keeps its on-device zipformer for live partials, exactly as today. In parallel it encodes the same microphone frames and uploads them to the Mac with the mode A request of section 5.1. At endpoint the Mac's final text replaces the phone's final text before the turn is sent. Live display and endpointing do not change, so live display cannot get slower. The visible change is that the final text can differ from the last partial, once, at endpoint.

The upload opens at the same moment the microphone does. Frames queue in memory (at most 5 s) while the tunnel opens. If the stream is not open after 1 s, the phone drops the Mac path for that capture and continues on its own model. Opening never delays the microphone or the phone's partials.

### 12.2 Streaming pass-through

The orchestrator passes the uplink body through to the recognizer service as a stream as it arrives. It does not read the whole body first, because that would make the speculative decode of section 12.3 impossible. The recognizer service listens on loopback only, decodes Opus incrementally in memory, and holds PCM in memory only. Closing the uplink body remains the end-of-utterance signal (section 4). There is no extra control message.

The orchestrator forwards the body unchanged, with the content type and the query parameters, and reads from the phone only as fast as the recognizer takes the bytes, so a slow recognizer limits how far it reads ahead. On the streamed path it buffers nothing and writes nothing to disk. A phone that disconnects mid-body cancels the upstream request. An `audio/ogg; codecs=opus` or `audio/L16` body is streamed; a multipart body (mode B, the OpenAI SDK and whisper.cpp compatibility mode, never the phone) is buffered and sent as multipart, and Starlette may spool a large part to a temporary file that the handler closes at once. `SOTTO_STT_STREAM=0` makes every body buffered, for a recognizer that takes multipart only (the whisper.cpp container stack).

A streamed body cannot be replayed, so there is no fallback for it: the whisper.cpp switchover (`SOTTO_STT_FALLBACK_URL`) applies only to buffered requests. When the recognizer answers `503` (`busy`, `model_not_loaded`) or cannot be reached, the phone gets `503` `stt_model_unavailable` with the recognizer's own `Retry-After` (the default of `audio_contract.RETRY_AFTER_SECONDS` when it sent none) and keeps its own text (section 12.7). A recognizer reject of the audio (`400`, `413`, `415`, `422`) is `422 audio_undecodable`. `GET /health/ready` carries `stt_available` (`api.md` section 4), so the phone knows whether to open the upload at all. The orchestrator logs no audio, transcript or `prompt` text, and does not forward `prompt` (the recognizer ignores it, and a query value would reach the HTTP client's request log).

### 12.3 Speculative decode rule

The Mac does not endpoint. The upload runs in real time, so arrival time tracks audio time.

- A packet is speech-bearing if it is larger than a DTX update packet and decodes above a fixed RMS floor. Both tests must hold: with "or", an encoder that ignores DTX sends small comfort-noise packets during silence and the gap would never fire.
- Opus DTX stops sending packets during silence (apart from an occasional small update), so the trigger is a gap, not a count of silent frames. The service keeps a timeline from the Ogg granule positions, with silence between packets counted as elapsed time, because DTX leaves no samples for silent stretches. If the platform encoder does not honor DTX, the same rule works on the RMS test.
- When no speech-bearing packet has arrived for 300 ms after speech, the service decodes the PCM received so far and caches the result with the audio position it covered.
- When the body closes, the service returns the cache if no speech-bearing packet arrived after that position. Otherwise it decodes the full buffer.
- If speech resumes, the cache is dropped, and the next pause re-arms the rule.

The rule only caches a decode. It never shortens or ends an utterance. The service enforces the 30 s cap of section 4 and applies no silence cut.

### 12.4 Timeout

The phone waits for the Mac text, from body close, for at most:

`350 ms + 50 ms per second of speech + 2 times the last measured link RTT`

with the whole expression capped at 900 ms. A 4 s command on a 20 ms RTT waits 590 ms. At expiry the phone sends its own final text, records `mac_stt=timeout` in the content-free turn timer log, and never retries. A Mac result that arrives after the timeout is discarded and never edits a turn that was already sent. If the last measured RTT is over 150 ms, the phone keeps its own text for that session and skips the upload.

The RTT is the round trip of the phone's `GET /health/ready` request over the data plane, refreshed in the background outside capture (at session start and every 30 s while the app is on screen) and cached with a timestamp. It is never the dial or setup time. With no sample, or one older than 60 s, the phone proceeds with the upload and uses 2 times 25 ms as the working RTT. The phone also reads `stt_available` from the same probe and opens no upload when it is false or the probe failed (`mac_stt=skipped_unavailable`; over 150 ms is `skipped_rtt`; the setting off is `skipped_disabled`).

### 12.5 Merge behavior

Parakeet returns punctuated, cased text, with some numbers as digits. The phone's fast-path matcher and name corrector read the zipformer's uppercase, unpunctuated form with numbers as words. On a Mac result the phone:

1. Produces `rawFull` by normalizing the Mac text: uppercase, punctuation removed, digits and currency spelled out as words, accents folded.
2. Runs the existing slot-only name corrector (section 11) on that `rawFull`, against the whole contact book.
3. Uses the Mac's own punctuation and casing as `finalText`, with the corrector's name rewrite applied to it. The phone's punctuation and truecasing models are skipped for that capture.

If normalization fails, the phone's text is used. If the Mac text is empty and the phone's is not, the phone's text is used. If only the Mac has text, the Mac's is used. Contact names are not sent to the Mac in this release.

Name-slot arbitration is a later phase. Parakeet garbles some rare names that the phone's biased zipformer gets right. The planned rule is to run the corrector on both texts and, when only the phone's slot resolves to a contact, splice the phone's resolved slot word into the Mac text. The first release ships without it.

### 12.6 Surfaces

All captures go through the phone's shared dictation engine, so the Mac path is implemented once and every surface gets it.

| Surface | Uses Mac text | Notes |
| --- | --- | --- |
| Wake popup (hands-free) | Yes | The speculative decode makes this the best case. The final snaps once before the turn is sent. |
| In-app voice mode (hands-free) | Yes | Same engine and behavior. |
| Push to talk | Yes | Adds the decode of the whole clip plus a round trip unless the speaker paused 300 ms before release. |
| Chat dictation (composer) | Yes | The text goes into the composer for review. The dictated span is replaced only if the owner has not edited it since the phone's final landed. No send happens, so there is no timeout pressure beyond 1 s. |
| Spoken yes or no confirmation | No | Short closed vocabulary, no contact bias, latency-sensitive. Stays on the phone. |

### 12.7 Failure modes

| Failure | Behavior |
| --- | --- |
| Mac not paired, link down, or recognizer service off | No upload opened; behavior identical to the phone-only path. |
| Upload cannot open in 1 s | Phone text for this capture. |
| Link drops mid-utterance | Phone text; no resume and no retry inside an utterance; the Mac frees the buffer when the request ends for any reason. |
| Mac `503` (busy or model not loaded) | Phone text; the phone remembers the refusal for 30 s and skips the upload. |
| Mac text empty or malformed | Phone text. |
| Timeout | Phone text; the late answer is discarded. |
| Barge-in or cancel during capture | The upload body closes and the Mac drops the buffer without decoding. A cancelled capture publishes nothing. |
| Both ends transcribe different words | The Mac text wins, except for the slot rule of section 12.5 once it ships. |

### 12.8 PCM16 fallback content type

If the platform Opus encoder or the phone's Ogg page writer proves unusable on a device, the phone uploads 16 kHz mono PCM16 (32 KB/s, still small on a direct path) instead. The content type is `audio/L16; rate=16000; channels=1`, big-endian (network order) samples as RFC 3551 defines `audio/L16`; the phone byte-swaps its little-endian PCM before sending, in the same chunked mode A body. The service accepts it on this path in addition to `audio/ogg; codecs=opus`; every other uplink type still yields `415`. Opus stays the default and the format of record. The phone chooses the format before the stream opens (the request head carries the `Content-Type`), so an encoder fault mid-capture fails that upload, the phone keeps its own text, and later captures use PCM16 for the rest of the process.

### 12.9 Privacy

Audio is ephemeral on the Mac. The streamed dictation path (the phone's path) decodes in memory and writes no audio file, no temporary file, and no log line containing audio or transcript text (it logs counts, durations, and timings only). See `docs/specs/threat-model.md` ("Audio: ephemeral").

### 12.10 Request and error details of the recognizer service

The recognizer service behind the orchestrator takes the mode A request of section 5.1 only: a raw body, so there is no multipart path and every other `Content-Type` is `415`. The body type is `audio/ogg; codecs=opus` or `audio/L16; rate=16000; channels=1` (section 12.8); an `audio/L16` type with another rate or channel count is `415`. The remaining parameters ride in the query string exactly as in section 5.1 (`model`, `language`, `response_format` of `json`, `verbose_json` or `text`, default `json`; `prompt` is accepted and ignored). `language` is accepted and the reply says `en`, because the model is English only; `model` is accepted and the reply names the loaded model. Errors use `{"error": {"message", "type", "code"}}`: `413 audio_too_long` when the audio passes the 30 s cap of section 4, `422 undecodable_audio` or `422 audio_too_short` (under 100 ms), `503 model_not_loaded` (`Retry-After: 5`), `503 libopus_unavailable` (`Retry-After: 5`, an Ogg Opus request when the recognizer could not load libopus) and `503 busy` (`Retry-After: 1`) when two requests are already in flight. The error `type` is `service_unavailable` for a `503` (`busy`, `model_not_loaded`, `libopus_unavailable`), as `api.md` types it, `server_error` for any other 5xx (`decode_failed`) and `invalid_request_error` for a 4xx. `GET /health` is `200` once the model is loaded and libopus is available, and `503` before, with no audio or text in the body. `x_sotto` carries `speculative: true` when the reply came from the cached decode of section 12.3.

## References

- iroh QUIC stream model and dial-by-key: [iroh docs, using QUIC](https://docs.iroh.computer/protocols/using-quic), [iroh 1.0 release](https://pinggy.io/blog/iroh_1_0_dial_keys_not_ips/), [iroh on docs.rs](https://docs.rs/iroh/latest/iroh/).
- Opus codec definition and speech bitrate guidance: [RFC 6716](https://datatracker.ietf.org/doc/html/rfc6716), [Hydrogenaudio Opus](https://wiki.hydrogenaudio.org/index.php?title=Opus).
- OpenAI-compatible STT request and `verbose_json` segments: [OpenAI speech-to-text guide](https://developers.openai.com/api/docs/guides/speech-to-text), [create transcription reference](https://developers.openai.com/api/reference/resources/audio/subresources/transcriptions/methods/create).
- Streaming TTS reference implementation (Opus/PCM, 24 kHz, chunked): [Kokoro-FastAPI](https://github.com/remsky/Kokoro-FastAPI), [Kokoro-FastAPI Opus how-to](https://github.com/remsky/Kokoro-FastAPI/wiki/HowTo-Opus).

