# sotto latency budgets and measurement

> Status: living contract. This document is the single source of truth for the voice loop's per-stage latency budgets and for how those numbers are measured. The numbers themselves come from the design (`docs/index.html`, FIG 3 "Request lifecycle & latency budget"); when this file and the design disagree, the design is the intent and this file should be corrected. Update this file in the same PR that changes a budget or the way it is measured.

## 0. Why budgets exist

sotto's whole reason to be a home server rather than a cloud call is perceived speed with privacy. The design commits to first audio back in roughly 1.5 to 2.5 seconds for a short command, and it hits that number not by making any one stage instant but by streaming: the first spoken sentence starts playing while the model is still generating and while later sentences are still being synthesized. That trick only holds if each stage stays inside its slice of the budget, so each stage gets a named target and a way to measure against it.

A budget is a threshold, not a promise about a specific run. It is objective (a millisecond number, pass or fail) but it only means something on real sotto silicon, so measuring it is a `test:hardware` acceptance, never a CI gate (see `docs/specs/testing.md` section 1). CI verifies the measurement harness logic with fakes; a human runs the harness against the real backends and records the numbers.

## 1. The budgets

For a short command, measured on a Mac mini (Apple Silicon) with the models resident:

| Stage | Metric | Budget | Source |
| --- | --- | --- | --- |
| STT (Parakeet TDT 0.6B v2) | transcription wall-clock for a short utterance | ~100 to 200 ms | design FIG 3, "~100 to 200 ms" |
| LLM (the one server model, Gemma 4 31B) | time-to-first-token | ~400 ms | design FIG 3, "TTFT ~400 ms" |
| TTS (Kokoro) | time to first audio chunk | ~150 ms | design FIG 3, "chunk ~150 ms" |
| End to end | perceived first audio for a short command | 1.5 to 2.5 s | design, "First audio back in roughly 1.5 to 2.5 seconds" |

These constants are pinned once in code as `LatencyBudget.design_default()` (`server/orchestrator/src/orchestrator/latency.py`) so the harness, the docs, and the hardware run all check the same thresholds. Changing a budget is a one-line change there plus a row here, in the same PR.

Why the end-to-end window is smaller than the sum of the stages: the stages overlap. STT completes on the uplink EOF, then the LLM begins; but TTS of the first sentence starts as soon as that sentence's tokens exist, so TTS first-chunk overlaps the tail of LLM generation, and playback overlaps synthesis of the rest. The perceived number is dominated by STT plus LLM-TTFT plus TTS-first-chunk plus a small jitter buffer, not by the full LLM decode or the full synthesis.

### 1.1 Phone fast path (`test:hardware`)

A covered spoken request (timer, alarm, flashlight, battery, media, the time) is answered on the phone. These are measured on the Pixel from the recognizer's final transcript (the design's evaluation table); the matcher timing also has a JVM benchmark guard in CI.

| Measure | Target |
| --- | --- |
| Matcher time per utterance | p99 5 ms or less |
| Extra time before a non-matching utterance's request leaves the phone | p99 10 ms or less |
| Final transcript to device action started | p95 150 ms or less |
| Final transcript to first reply audio, voice loaded | p50 500 ms or less, p95 1,000 ms or less |
| Mac: `tool.result` received to the reply's first content chunk on the template path | 50 ms or less |
| End-of-speech to first audio for a covered request routed to the Mac | record before and after; the second model pass should disappear |

### 1.2 Mac final text for dictation (`test:hardware`)

When Mac transcription is on (`docs/specs/audio.md` section 12), the phone replaces its own final text with the Mac's. The new term is the time from body close (the end of the upload) to the Mac's final text arriving on the phone, direct path, Mac idle.

| Case | Budget |
| --- | --- |
| Hands-free, any length up to 10 s | Mac final text within 150 ms of body close (the speculative decode normally has it ready before the phone's own endpoint) |
| Push to talk, a 4 s clip | Mac final text within 350 ms of body close |
| Timeout before the phone sends its own text | `350 ms + 50 ms per second of speech + 2 times the last measured link RTT`, capped at 900 ms |

The numbers come from bake-off CPU runs on the Mac mini, so they are targets until measured. Real values are recorded under `test:hardware` (section 4). A relay path is covered by the RTT term of the timeout; if the last measured RTT is over 150 ms the phone keeps its own text for that session. The RTT is the cached round trip of `GET /health/ready` (refreshed every 30 s in the background); with none, or one over 60 s old, the timeout uses 2 x 25 ms.

## 2. What each metric means

- **STT wall-clock.** Time from handing the complete utterance to the recognizer until the transcript is back. Parakeet TDT 0.6B v2 is a batch recognizer (the phone owns endpointing and closes the uplink body, `docs/specs/audio.md` section 4), so this is a single decode, not a stream. The backend also reports `decode_ms` and `rtf` under the response `x_sotto` diagnostics (`audio.md` section 5.2); the harness records both the backend number and its own independent wall-clock, and the budget check uses the wall-clock.
- **LLM time-to-first-token.** Time from prompt submission until the first content token streams back. This is the number that lets the first sentence reach TTS early; the full decode time is hidden behind playback and is not budgeted here. (The chat-completion streaming path is `docs/specs/testing.md` section 6; a dedicated TTFT harness for the real model is future work, tracked with the LLM-serving issues.)
- **TTS first-chunk.** Time from the synthesis request until the first audio bytes arrive. Per `audio.md` section 6.2 the server flushes the `OpusHead`/`OpusTags` pages first and then the first audio chunk before synthesis completes, so the phone can begin playback after a 40 to 60 ms jitter buffer. First-chunk latency, not total synthesis time, is what the listener feels.
- **End-to-end perceived first audio.** Time from the user finishing speaking (uplink body close) until the first audio plays on the phone. This is the human-facing number and is judged both objectively (the harness sum on hardware) and by ear (`test:manual`, `docs/specs/testing.md` section 8.3).

## 3. The measurement harness

`server/orchestrator/src/orchestrator/latency.py` provides the harness:

- `LatencyBudget.design_default()`: the thresholds in section 1.
- `measure_transcription(client, request, *, clock=...)`: times one transcription through any `SttClient`, returning `TranscriptionLatency` (measured wall-clock plus the backend's `decode_ms` and `rtf`).
- `measure_synthesis(client, request, *, clock=...)`: drains one synthesis stream through any `TtsClient`, returning `SynthesisLatency` (time-to-first-chunk, total time, chunk and byte counts).
- `TranscriptionLatency.within(budget)` and `SynthesisLatency.within(budget)`: the pass/fail check against a budget.

The harness depends only on the STT and TTS client protocols (`audio.md` sections 5 and 6), so the same code measures the scripted fakes in CI and the real Parakeet and Kokoro backends on the Mac. Its clock is injectable, so CI tests are deterministic without sleeping; on hardware it uses the default monotonic `time.perf_counter`.

### CI coverage (`test:ci`)

`server/orchestrator/tests/test_latency.py` pins the harness logic against the scripted fakes with an injected clock: it asserts that transcription measurement reports both the wall-clock and the backend diagnostics, that synthesis measurement captures the first chunk before the total (the streaming property) and counts bytes, that an empty stream reports first-chunk equal to total, and that the budget classification flags an over-budget measurement. These never load a model and never assert a real acoustic latency; they prove the harness measures what it claims.

## 4. Hardware acceptance (`test:hardware`)

The real numbers are captured on a Mac mini with the speech stack resident, as part of Phase 3 milestone acceptance (`docs/specs/testing.md` section 8.3). This cannot be closed by an autonomous runner. Post and run this checklist:

```markdown
## Human acceptance required: voice-loop latency budgets

CI-tier work (the harness and its tests) is complete and green on this PR. The
following need real sotto hardware and cannot be verified by a runner.

### test:hardware
- [ ] STT latency: transcribe the shared short-command fixture with real
      Parakeet TDT 0.6B v2 on the Mac (the service of `docs/specs/audio.md` section 12).
  - Run: drive `measure_transcription` against the Parakeet backend with the
    fixture utterance; record `measured_ms`, `decode_ms`, `rtf`.
  - Hardware: Mac mini (Apple Silicon)
  - Expect: `measured_ms` within the STT budget (~100 to 200 ms).
- [ ] Mac final text latency: dictate a hands-free command and a 4 s push to talk
      clip with Mac transcription on.
  - Run: on the phone, log body close to Mac text arrival (`mac_stt` timing in the
    content-free turn timer log) for 2 s, 4 s, 6 s, 8 s and 10 s utterances, direct
    path; also with a long generation running on the served model.
  - Hardware: Pixel-class phone and Mac mini (Apple Silicon)
  - Expect: within 150 ms (hands-free) and within 350 ms (push to talk, 4 s clip),
    and no timeout fallbacks (`mac_stt=timeout`) in normal use.
- [ ] TTS first-chunk latency: synthesize a one-sentence reply with real Kokoro.
  - Run: drive `measure_synthesis` against the Kokoro backend; record
    `first_chunk_ms` and `total_ms`.
  - Hardware: Mac mini (Apple Silicon)
  - Expect: `first_chunk_ms` within the TTS budget (~150 ms) and strictly less
    than `total_ms`.
- [ ] End-to-end perceived first audio for a short command.
  - Run: a full spoken turn over the loop; measure utterance-end to first audio.
  - Hardware: Mac mini (Apple Silicon)
  - Expect: within the 1.5 to 2.5 s window.

Record the measured numbers in the Phase 3 Decision Log alongside this checklist,
then set the issue to `status:done`.
```

Record the observed numbers (not just pass/fail) in the milestone Decision Log, so the budgets can be revisited against reality if a stage is consistently over or comfortably under.

## 5. Open items (tracked, not blocking)

- A dedicated LLM time-to-first-token harness against the real Gemma model, sharing this module's shape; deferred to the model-serving issues.
- Relay-path budgets: the numbers here assume a direct iroh path on the home LAN. The relay fallback adds a network leg and would want its own, looser window; not measured until the relay path is exercised (`docs/specs/testing.md`, Phase 0 `test:manual`).
- Barge-in responsiveness (time from speech onset to synthesis abort) is a feel judgment today (`test:manual`); a millisecond budget for it can be added here once there is a way to measure it deterministically.

## References

- Design latency figures: `docs/index.html` FIG 3 and the "Low perceived latency" principle.
- Audio wire contract (STT/TTS shapes, streaming rules, `x_sotto` diagnostics): `docs/specs/audio.md` sections 5 and 6.
- Test tiers and the autonomy boundary: `docs/specs/testing.md` sections 1, 2, and 8.3.
