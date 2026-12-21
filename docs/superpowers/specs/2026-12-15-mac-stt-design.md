# Design: transcribe on the Mac with Parakeet, keeping live streaming

Status: approved by the owner on 2026-12-15 (decisions in section 7). Tracks hey-sotto/sotto#103. No product code ships with this document.

## 1. Summary

The owner decided on 2026-12-14 that, when the Mac is reachable, speech is transcribed on the Mac with NVIDIA Parakeet, so long as words still appear live while the owner speaks and a voice turn starts as fast as it does now. The phone keeps its on-device zipformer for live partials and for every case where the Mac is not reachable.

Recommendation, in three lines:

1. **Shape (a): hybrid.** The phone streams live partials from its own zipformer exactly as today and, in parallel, streams the same microphone frames to the Mac as Opus over the existing `sotto/data/1` HTTP path. The Mac runs Parakeet TDT 0.6B v2 and its result replaces the phone's final text at endpoint. Nothing about live display or endpointing changes.
2. **Speed.** The Mac decodes speculatively as soon as no speech has arrived for 300 ms, so in hands-free capture the Parakeet text is ready before the phone's own endpoint fires. The added time before a turn is sent is about one link round trip (tens of milliseconds on a direct path). Push to talk adds the decode itself, 60 to 250 ms for 2 to 10 s of speech. If the Mac has not answered within `350 ms + 50 ms per second of speech + 2 times the last measured link RTT` (the whole expression capped at 900 ms), the phone sends its own final text.
3. **Privacy.** Contact names do not go to the Mac. The phone runs its existing slot-only name corrector on the Parakeet text. Raw audio now crosses the link, which changes the privacy page and the threat model; the owner settled the default and the toggle in section 7.

## 2. Goals, non-goals, anti-goals

Goals: far-field and command accuracy of Parakeet (bake-off: far-field WER 21% against 46% for the shipped zipformer with beam search, commands 0.5% against 4.0%); live partials while speaking; no slower turn start; graceful fallback with no lost turn; audio never persisted anywhere.

Non-goals: replacing the phone's model, moving endpointing to the Mac, multilingual recognition, speaker identification, Mac-side streaming recognition in the first release.

Anti-goals: a design that makes the phone worse when the link is down or slow; any path that writes audio or transcripts to disk or logs on the Mac; any new internet-facing surface.

## 3. What exists today

- **Phone.** `OnDeviceDictation` reads 100 ms PCM frames from one `AudioRecord`, feeds a sherpa-onnx streaming zipformer (beam search with per-capture hotwords), shows punctuated partials live, and on endpoint produces `rawFull` (name-corrected, unpunctuated, numbers as words, read only by the fast-path matcher) and `finalText` (punctuated and truecased). Endpointing uses sherpa's default `EndpointConfig` (not overridden in `SttDecoding.kt`), which means about 1.2 s of trailing silence after speech in hands-free mode, or the hold release in push to talk.
- **Mac.** `POST /v1/audio/transcriptions` already exists (`audio.py`, `audio.md` section 5) with an `SttClient` boundary, a `ParakeetSttClient` and a whisper fallback. It reads the whole uplink body, then forwards it to a recognizer at `SOTTO_STT_URL` (default loopback port 8001). `audio.md` section 4 already gives the phone endpointing and makes closing the uplink body the end-of-utterance signal. No client drives the path today, and no recognizer service is shipped (`server/stt` holds only the whisper.cpp container).
- **Transport.** The sidecar bridges `sotto/data/1` streams to the orchestrator as HTTP; the phone's `SidecarDataPlane` frames requests over a local socket. Opus is the specified uplink codec; the phone has no Opus encoder yet.
- **Spec gap to fix.** `audio.md`, `latency-budgets.md` and the default `SOTTO_STT_MODEL` say "Parakeet V3". The model measured and recommended here is Parakeet TDT 0.6B **v2** (English). v3 is multilingual and was not scored. Section 5.8 covers the rename.

## 4. Measurements

All numbers were taken on the Mac mini that runs sotto (Apple M4 Pro, 12 cores, 48 GB) with the served model `gemma4:31b-mlx` resident, using sherpa-onnx 2.0.4 CPU from a scratch virtual environment. "Idle" means gemma loaded and not generating. "Generating" means a long generation was running on the served model throughout the run (no other model was loaded). Other unrelated builds were running on the machine, so the 1-minute load average was 4 to 11 during the runs (recorded with each result). That makes the numbers conservative; a quiet rerun of the idle 10 s case matched the loaded one within 1 ms (223 ms against 224 ms). Test clips are LibriSpeech clean and other utterances picked by length (four per length, three repetitions each, after a warm-up decode). The harness and raw results are kept with the worker report, not in this repository.

### 4.1 Parakeet TDT 0.6B v2 int8, offline decode (the final text)

Median decode time in milliseconds for a clip of the given length. Model load takes 0.8 s. Peak resident memory was 2.2 GB in the bake-off.

| Speech length | Idle, 4 threads | Generating, 4 threads | Idle, 2 threads | Generating, 2 threads | Idle, 8 threads |
|---|---|---|---|---|---|
| 2 s | 58 | 65 | 78 | 88 | 75 |
| 4 s | 99 | 114 | 146 | 159 | 123 |
| 6 s | 142 | 178 | 215 | 228 | 163 |
| 8 s | 182 | 226 | 279 | 298 | 209 (p90 568) |
| 10 s | 223 | 252 | 348 | 370 | 542 (p90 710) |

Reading: decode is about 2% of audio duration at 4 threads. Generation on the GPU costs 10 to 25% more decode time and no outliers. Eight threads oversubscribe 12 cores shared with other work and produced the only tail spikes, so 4 threads is the recommended setting. The Core ML execution provider in sherpa-onnx loads and runs the int8 model but was slower (about 350 ms against 232 ms for a 6 s clip at 2 threads), so a Core ML or Neural Engine build is not a win for this model through sherpa-onnx. A Core ML Parakeet through FluidAudio (named in `server/stt/README.md`) was not measured and stays an alternative.

### 4.2 Streaming models, partial latency

Audio was fed in real time in 100 ms chunks. "Partial lag" is wall time minus audio time at the moment the text changed. "Final" is compute after the last audio sample plus 0.5 s of padding.

| Model | Decode per 100 ms chunk | Partial lag (median, p90) at 2 to 10 s | Final after speech end | First partial at |
|---|---|---|---|---|
| Nemotron streaming 0.6B, 160 ms, idle | 26 to 28 ms flat | 33 to 38 ms, p90 36 to 65 ms | 76 to 127 ms | 0.8 to 1.3 s of audio |
| Nemotron streaming 0.6B, 160 ms, generating | 27 to 31 ms flat | 36 to 40 ms, p90 39 to 43 ms | 86 to 128 ms | similar |
| Parakeet Unified 0.6B streaming, 240 ms, idle | 41 ms at 2 s rising to 128 ms at 10 s | 54 ms at 2 s rising to 531 ms at 10 s; p90 3.2 s at 10 s | 0.4 to 1.0 s | 1.1 to 1.3 s of audio |
| same, generating | 46 ms rising to 145 ms | 59 ms rising to 1.2 s; p90 4.8 s at 10 s | 0.5 to 1.1 s | similar |

Reading: Nemotron streams comfortably on the Mac, but the bake-off scored it well below Parakeet offline (far-field 31.4 to 32.4 against 21.2, commands 8.04 against 0.50 unless padded, and it dropped the first word of commands), so a Nemotron stream would improve partials without delivering the accuracy the owner wants. The Parakeet Unified streaming build gets slower as the utterance grows (decode per 100 ms exceeds real time past about 7 s, and the slowest partials fall seconds behind), which makes it unusable for this purpose in sherpa-onnx 2.0.4. Both facts rule out shape (b) for now.

### 4.3 What was not measured

Phone-side numbers (zipformer drain time at endpoint, Opus encode cost, `numThreads`), real-voice accuracy of the owner, relay-path round trips, and the effect of a concurrent Parakeet decode on gemma time to first token. Each is a `test:hardware` item in section 9.

## 5. Decisions

### 5.1 Streaming shape

| Option | What the owner sees | Cost | Verdict |
|---|---|---|---|
| (a) Hybrid: phone partials, Mac final | Words appear live from the phone as today; the final text snaps to the Parakeet result at endpoint. | Phone encodes and uploads audio. Mac decodes once per utterance. Nothing new in the live path, so live display cannot get slower. | **Recommended.** |
| (b) Mac streams partials back (Nemotron or Parakeet Unified) | Partials come from the Mac. | Section 4.2: Nemotron is less accurate than Parakeet offline, Unified degrades with length. The partials depend on the link. | Rejected for now. |
| (c) Mac re-decodes the growing buffer every 500 ms with offline Parakeet and sends partials back | Partials have Parakeet quality, about 0.5 s behind plus decode. | About 2 s of CPU per 10 s utterance (quadratic), partial text rewrites mid-sentence, needs a downlink partial stream and a merge rule against the phone's partials. | Possible phase 2, only if the snap at endpoint feels wrong in use. |

Because the live path stays on the phone, the condition "so long as we can still stream" holds by construction. The visible change is that the final text can differ from the last partial (for example "arkaffe" becomes "Okafor"). That snap happens once, at endpoint, before the turn is sent.

### 5.2 Transport

Reuse the optional server audio path in `audio.md`: `POST /v1/audio/transcriptions` in mode A (chunked `audio/ogg; codecs=opus` body, 16 kHz mono, 20 ms frames, 24 kbps VBR with DTX, `response_format=verbose_json`), over the existing `sotto/data/1` plane. No new ALPN: `audio.md` section 10 already says a raw-audio ALPN is not justified, and the measurements do not change that (a 10 s utterance is about 30 KB).

- **Chunking.** One 20 ms Opus packet per frame, grouped into Ogg pages of about 100 ms (the phone's frame size), flushed as produced. Closing the body is the end-of-utterance signal, exactly as `audio.md` section 4 says. No extra control message.
- **Capture start.** The upload opens at the same moment the microphone does. Frames queue in memory (at most 5 s) while the tunnel opens. If the stream is not open after 1 s, the phone drops the Mac path for this capture and continues on its own model. Opening never delays the microphone or the phone's partials.
- **Mac side.** The orchestrator passes the request body through to the recognizer service as a stream (today it reads the whole body first, which makes speculative decoding impossible). The service decodes Opus incrementally in memory and holds PCM in memory only.
- **Link drops mid-utterance.** The phone's upload errors, the phone marks the Mac result `failed` for this capture, and the capture finishes on its own final text. There is no resume and no retry inside an utterance. The Mac frees the partial buffer when the request ends for any reason.
- **Stale answers.** A Mac result that arrives after the timeout is discarded. It never edits a turn that was already sent.
- **Codec risk.** Android's platform Opus encoder (`audio/opus` through `MediaCodec`, API 29 and later) is expected to be present on GrapheneOS, but `MediaMuxer` cannot write Ogg to a stream, so the phone needs a small Ogg page writer (the Mac has Ogg page handling in `ogg.py` for the downlink, but it re-frames existing pages and does not build a stream from raw Opus packets, so the phone writer is new work). If the encoder or writer proves troublesome, the fallback is 16 kHz PCM16 (32 KB/s, still small on a direct path), which needs a one-line addition to the uplink content types in `audio.md`. This is an implementation spike inside issue 6 below.

### 5.3 Latency budget

Reference: `latency-budgets.md` budgets STT at about 100 to 200 ms on the Mac and lists the phone fast path from the final transcript. The new term is the time from the end of speech to the Mac's final text arriving on the phone.

| Case | Today (phone only) | With Mac Parakeet |
|---|---|---|
| Hands-free, any length up to 10 s | Final text at endpoint plus the zipformer drain and punctuation (tens of ms; measure on the phone). | Mac decodes speculatively 300 ms into the 1.2 s trailing silence and has the text before the phone's endpoint (decode 58 to 250 ms is under the 900 ms left). Added: one round trip, about 5 to 30 ms on a direct path. The phone's own final runs in parallel and is no longer the gate. |
| Push to talk, release ends the capture | Final text right after release. | The speculative decode only helps if the speaker paused 300 ms before releasing. Otherwise added: Opus tail flush (a few ms) plus decode of the whole clip (58 to 250 ms) plus a round trip. A typical 3 to 4 s command adds about 100 to 130 ms. |
| Relay path | n/a | The relay round trip is covered by the `2 times RTT` term of the timeout below, and the 900 ms cap still holds. If the last measured RTT is over 150 ms, hands-free and push to talk stay on the phone's text for that session (the link is slow enough that the wait would exceed what accuracy buys). |

**Speculative decode rule.** The Mac does not endpoint. The upload runs in real time, so arrival time tracks audio time. A packet is speech-bearing if it is larger than a DTX update packet and decodes above a fixed RMS floor. Both tests must hold: with "or", an encoder that ignores DTX sends small comfort-noise packets during silence and the gap would never fire. Opus DTX stops sending packets during silence (apart from an occasional small update), so the trigger is a gap, not a count of silent frames: when no speech-bearing packet has arrived for 300 ms after speech, the Mac decodes the PCM received so far and caches the result with the audio position it covered. The service keeps a timeline from the Ogg granule positions (with silence between packets counted as elapsed time), since DTX leaves no samples for silent stretches. When the body closes, it returns the cache if no speech-bearing packet arrived after that point; otherwise it decodes the full buffer. If the platform encoder does not honor DTX the same rule works on the RMS test, and issue 6 verifies which applies on the device (DTX may be turned off for this path, since the bandwidth saved is trivial). If speech resumes, the cache is dropped and the next pause re-arms the rule. This only validates the phone's endpoint; it never cuts the utterance.

**Timeout.** The phone waits for the Mac text from body close until `350 ms + 50 ms per second of speech + 2 times the last measured link RTT`, with the whole expression capped at 900 ms (a 4 s command on a 20 ms RTT waits 590 ms; a 10 s command reaches the 900 ms cap once the RTT is above 25 ms). The value is above twice the generating-state worst-case decode time at each length (4 s: about 130 ms, 10 s: about 270 ms) so a slow decode is absorbed and a stuck one is not. At expiry the phone sends its own final text, records `mac_stt=timeout` in the content-free turn timer log, and never retries. A fast-path command (timer, alarm) follows the same rule: the matcher reads whichever text won.

**Budget to add to `latency-budgets.md`** at implementation: Mac final text on the phone within 150 ms of body close for hands-free, within 350 ms for push to talk of a 4 s clip, direct path; and the timeout above. The bake-off numbers here are CPU on the mini; real values are recorded under `test:hardware`.

### 5.4 Endpointing stays on the phone

No change. The phone's recognizer endpoint (or the hold release) closes the upload body. The Mac rejects nothing for being "too long" before the 30 s cap in `audio.md` section 4 and applies no silence cut. The speculative rule above only caches a decode; it cannot shorten or end an utterance.

### 5.5 Merging the Mac text into the phone pipeline

Parakeet returns punctuated, cased text, with some numbers as digits. The phone's matcher and name corrector read the zipformer's uppercase, unpunctuated, numbers-as-words form. So on a Mac result the phone:

1. Produces `rawFull` by normalizing the Mac text: uppercase, punctuation removed, digits and currency spelled out as words (the bake-off scoring harness has a tested equivalent; port it to Kotlin and test it against `fast-path.json` and the held-out set), accents folded.
2. Runs the existing `TranscriptNameCorrector` on that `rawFull` against the whole contact book, unchanged.
3. Uses the Mac's own punctuation and casing as `finalText` (skipping the phone's punctuation and truecasing models for that capture), with the corrector's name rewrite applied to it.

**Name-slot arbitration.** Parakeet also garbles rare names (measured on the synthesized commands: "Dr Okafor" became "Dr. Arcafer", "Aaliyah Nakamura" became "K. Leonakimiori"). The phone's biased zipformer sometimes gets those right. Rule: run the corrector on both texts; if the Mac text's slot does not resolve to a contact and the phone text's slot does, keep the Mac text and splice the phone's resolved slot word in. Everything outside the slot stays Parakeet. This is a second-phase improvement (issue 8), because the first release can ship with step 2 alone.

When the Mac text is empty and the phone's is not, use the phone's. When only the Mac has text (phone recognizer failed), use the Mac's. The yes or no captures of the spoken confirmation (`contactBias = false`) are not sent to the Mac (section 5.9).

### 5.6 Name biasing

| Option | Privacy | Accuracy | Verdict |
|---|---|---|---|
| A. No names to the Mac. Phone-side slot correction and arbitration (section 5.5). | Nothing new leaves the phone besides audio. | Fixes near-miss first names; cannot fix names Parakeet mangles beyond the corrector's 0.34 distance. | **Recommended default.** |
| B. Send the capture's hotword phrases (up to 50 contact names with command prefixes) with each upload; Parakeet applies them as hotwords. | The Mac sees up to 50 names of the contact book on every capture, held in memory for the request. Numbers are never sent. | Unproven: sherpa-onnx 2.0.4 accepts hotword arguments for the NeMo transducer, but a trial with a stand-in vocabulary changed no output, so real gains need a correct SentencePiece vocabulary and a measured test. | Owner decision. Spike first (issue 11); do not ship without a measurement. |
| C. Send only the names the owner marks as important. | Smaller disclosure. | Same unproven mechanism. | Variant of B. |

Flagged as owner decision 1. If the owner picks B or C, it is a privacy change: update the privacy page, the threat model asset table (contact names to the Mac), and `app/CLAUDE.md` ("No phone number reaches the Mac" stays true; names would be new).

### 5.7 Privacy and threat model

- **Audio is ephemeral on the Mac.** Decode Opus to PCM in memory. The recognizer service writes no audio file, no temporary file and no log line containing audio or transcript text (log only counts, durations and timings). Nothing is added to the store: the transcript reaches the store only as the chat turn text, as today. A test on the service asserts no file under its working or temp directories changes during a request.
- **Covered by the e2e link.** The audio rides the same iroh QUIC connection and allowlist as chat text. The recognizer service listens on loopback only and the orchestrator remains the only caller (`enforce_peer_header` stays in force). The Mac exposes nothing new to the internet.
- **What changes.** Today `docs/privacy.html` says the audio "is not sent to the Mac in normal use". After this change it is, to the owner's own Mac, when the setting is on. A compromised Mac now gains raw speech (including voice characteristics), not only text. Treat that as an increase of the Mac's exposure, not of any third party's: no new party sees audio.
- **Threat model edits (`threat-model.md`).** Assets table, "Live audio in flight": audio now crosses the phone to Mac boundary during a turn when Mac transcription is on, and is in Mac memory for the decode only. Trust boundaries: phone to Mac boundary carries audio. Adversaries: add a compromised-Mac row noting audio exposure. "Audio: ephemeral" section: add the Mac memory-only rule and the no-disk, no-log test. Residual risks: operating-system swap on the Mac can page memory (not a sotto write).
- **Privacy page.** Replace the two statements on lines about microphone audio and speech services, and add the setting name and the default (on for every paired phone once the Mac runs the service, section 7 decision 2).
- **Setting.** A phone Settings toggle "Use my Mac for speech recognition when connected" and a Mac-side switch that enables the service at all (section 5.8). Per capture, the phone shows nothing new; the microphone indicator is unchanged.

### 5.8 Where it runs on the Mac

| Option | Notes | Verdict |
|---|---|---|
| In the orchestrator process | Adds the 2.2 GB model and a native library to the process that serves everything else. A crash or leak takes the brain down. | Rejected. |
| A supervised service, like the sidecar and Ollama | A small Python service (sherpa-onnx, in-memory Opus decode, offline decode behind a single-worker queue) on loopback port 8001, which is already the default `SOTTO_STT_URL`. The existing `ParakeetSttClient`, health check, `503 Retry-After` mapping and whisper fallback stay in use. | **Recommended.** |
| Parakeet through FluidAudio on the Neural Engine | Named in `server/stt/README.md`. Not measured here. May free CPU, but adds a Swift dependency and a second recognizer to maintain. | Keep as a later comparison, only if CPU contention shows up in hardware tests. |

Details for the service:

- **Model and size.** `sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8`: 634 MB on disk, 2.2 GB resident, 0.8 s load. Recommended resident while Mac transcription is enabled; loading on demand would cost about 1 s on the first turn. One decode at a time, 4 threads, a queue depth of 2 (a third request gets `503`, and the phone falls back).
- **Model and library licenses.** The model is CC-BY-4.0: attribution (NVIDIA Parakeet TDT 0.6B v2, via the sherpa-onnx export) must appear in the Mac app's licenses screen and in the docs. The sherpa-onnx library is Apache-2.0. Opus decoding uses libopus (BSD-3-Clause) called through `ctypes`. PyAV was dropped because its macOS wheel links GPL libx264 and libx265 into libavcodec, which a bundle cannot remove, and it would add the FFmpeg source-offer duty. The Mac app bundle ships its own libopus build, and its BSD-3 notice goes on the licenses screen.
- **Install and supervise.** The mac-app installs and supervises it as a launchd agent next to the sidecar (Services pane row, off until enabled). Download of the model happens when the owner enables the setting, from the upstream release, with a pinned SHA-256 (the same pinned-hash practice as `fetch-sherpa-models.sh`), reported in the Models pane with progress. No model is vendored in the app bundle.
- **Model tag.** `SOTTO_STT_MODEL` default becomes `parakeet-tdt-0.6b-v2` and specs stop saying V3 (a docs edit in issue 1). The multilingual v3 build is available from the same source and stays an untested option.
- **Memory fit.** gemma at about 20 GB plus Parakeet at 2.2 GB fits comfortably on a 48 GB Mac. On smaller Macs the 110M Parakeet (134 MB, about 0.8 GB resident, far-field WER 30.4%) is a follow-up tier, not part of this design.

### 5.9 Surfaces

All three capture through the shared `VoiceEngines.dictation` (`OnDeviceDictation`), so the Mac path is implemented once inside that engine behind a `MacTranscriber` seam, and each surface gets it through its existing `OwnedDictation` binding.

| Surface | Uses Mac text | Notes |
|---|---|---|
| Wake popup (hands-free) | Yes | Speculative decode makes this the best case. The final snaps once before the turn is sent. |
| In-app voice mode (hands-free) | Yes | Same engine and behavior. |
| Chat dictation (composer) | Yes | The final text goes into the composer for review. Replace the dictated span with the Mac text only if the owner has not edited it since the phone's final landed; otherwise keep the owner's edit. No send happens, so there is no timeout pressure beyond 1 s. |
| Spoken yes or no confirmation | No | Short, closed vocabulary, `contactBias = false`, 8 s window, latency-sensitive. Stays on the phone. Owner decision 4. |

### 5.10 Failure modes

| Failure | Behavior |
|---|---|
| Mac not paired, link down, or recognizer service off | No upload opened; behavior identical to today. |
| Upload cannot open in 1 s | Phone path for this capture. |
| Link drops mid-utterance | Phone path; no retry; Mac frees buffers. |
| Mac `503` (busy or model not loaded) | Phone path; the phone remembers the refusal for 30 s and skips the upload. |
| Mac text empty or malformed | Phone path. |
| Timeout | Phone path; late answer discarded. |
| Barge-in or cancel during capture | The upload body closes and the Mac drops the buffer without decoding (a cancelled capture publishes nothing, as the capture ledger already requires). |
| Both ends transcribe different words | Mac wins except for the slot rule in section 5.5. |

## 6. Phone quick fix (independent of this design)

The bake-off measured `numThreads` 1, 2, 4 at real-time factor 0.034, 0.026, 0.024 on the Mac, so on the Mac 2 threads cost about 8% of speed, and the hypothesis to test is that on the phone they free two cores for the wake word engine, and the report attributes occasional 183 ms decode spikes to contention, which is a hypothesis to test on the phone, not a phone measurement (the 0.034 to 0.024 factors are Mac numbers). This is a separate small task: change the recognizer thread count (and compare greedy against the app's beam search) on the owner's phone, with the wake word engine on and off, and keep whatever holds real-time factor under 1 with margin. It needs a phone measurement (`test:hardware`), touches only `voice/` (guide: `app/.../voice/CLAUDE.md`), and does not depend on any other issue below. It also reduces the cost of running the encoder and uploader in this design.

## 7. Owner decisions (2026-12-15)

The owner approved this design on 2026-12-15 with these answers.

1. **Names to the Mac for biasing.** Measure first. Ship option A. Run the hotword spike (issue 11) with a real SentencePiece vocabulary, sending up to 50 contact names per capture. Names reach the Mac in a release only if that measurement shows a real gain, and then only with the privacy page and threat model updated (option B). Numbers are never sent.
2. **Default and disclosure.** On by default on every paired phone, existing installs included, whenever the Mac runs the recognizer service, with a one-time notice in Settings and a toggle to turn it off. The Mac-side service stays opt-in in the Mac app, so audio reaches a Mac only after its owner installs the service. The privacy page states this default.
3. **Push to talk latency.** Accepted: push to talk uses the Mac text too. Measure the added time on the phone (issue 10) and revisit if it feels slower.
4. **Confirmation captures stay on the phone.** Yes.
5. **Model language.** Parakeet TDT 0.6B v2, English.
6. **Uplink codec.** Opus, with PCM16 as the documented fallback.

## 8. Docs to update during implementation

`docs/specs/audio.md` (add a "Mac-assisted dictation" section: hybrid flow, streaming pass-through, speculative decode rule, merge behavior; mark the path as driven by the phone; rename V3 to v2), `docs/specs/threat-model.md` (section 5.7), `docs/specs/latency-budgets.md` (new rows and the timeout), `docs/privacy.html` (the two statements and the toggle), `docs/specs/config-and-secrets.md` (new STT service variables), `server/stt/README.md`, and the relevant `CLAUDE.md` guides in each PR (`app/CLAUDE.md`, the voice guide, `server/orchestrator/CLAUDE.md`, `mac-app/CLAUDE.md`, `deploy/CLAUDE.md`). Credits and the CC-BY-4.0 attribution go in the Mac app's licenses screen.

## 9. Issue breakdown

Each issue is independently testable and lists the guides its worker reads first (root `CLAUDE.md` always applies).

| # | Task | Tests | Guides |
|---|---|---|---|
| 1 | Spec and privacy docs (section 8): audio.md section, threat-model, latency budgets, privacy page, v3 to v2 rename. Docs only, `[skip claude-md]` unless a guide changes. | Link and wording checks; existing doc tests. | root |
| 2 | Recognizer service: sherpa-onnx Parakeet v2 service on loopback (OpenAI transcription shape, mode A streaming body, in-memory incremental Opus decode with a library chosen by a short spike, single worker queue, speculative decode rule, `503`, no disk or log of audio or text). | Unit tests with recorded Opus fixtures; "no file written, no text logged" test; speculative-cache validity tests (speech resumes, speech-bearing packet after the cached point, gap shorter than 300 ms, gap with DTX packets only). | `server/orchestrator/CLAUDE.md` (STT client boundary), `deploy/CLAUDE.md` |
| 3 | Orchestrator: stream the uplink body through to the service instead of buffering; expose Mac STT availability to the phone; keep `enforce_peer_header`; model tag default; `x_sotto` timings. | Contract tests per `audio.md` section 9; streaming pass-through test with a slow body; fallback tests. | `server/orchestrator/CLAUDE.md` |
| 4 | Mac app: Services row and launchd agent for the service, opt-in switch, model download with pinned hash and progress, licenses attribution. | Swift unit tests for supervision and download verification; manual install on the mini. | `mac-app/CLAUDE.md`, `deploy/CLAUDE.md` |
| 5 | Sidecar: prove a long-lived chunked request body of 1 to 30 s flows through the `sotto/data/1` bridge while the response is read, under direct and relay paths; fix only what fails. Expected to need tests, not code. | Rust integration test with a chunked upload and a concurrent response. | `sidecar/CLAUDE.md`, `docs/specs/transport.md` |
| 6 | Phone transport and encoder: chunked upload client over `SidecarDataPlane` with the 1 s open limit and 5 s queue; Opus encoder and Ogg page writer from the existing frame stream (spike: `MediaCodec` Opus on GrapheneOS; fallback PCM16). | JVM tests for the Ogg writer and upload state machine with a fake data plane; encoder round trip on device. | `app/CLAUDE.md` |
| 7 | Phone integration: `MacTranscriber` seam inside `OnDeviceDictation`; timeout rule; text normalization to `rawFull`; name correction on the Mac text; Mac punctuation as `finalText`; composer replace-if-unedited; confirmation captures excluded; a content-free `mac_stt` outcome and timing in the turn timer log. | Capture-ledger and coordinator tests extended (Mac result, timeout, late result, link drop, cancel); normalizer tests against the fast-path fixtures and recorded Parakeet outputs. | `app/CLAUDE.md`, voice guide (`OnDeviceDictation`, ownership, capture ledger) |
| 8 | Name-slot arbitration (phase 2): splice the phone's resolved slot into the Mac text when only the phone's resolves. | Slot-corrector unit tests including the two-Ben and surname cases the voice guide forbids regressing. | voice guide (dictation biasing section) |
| 9 | Settings and disclosure: toggle, on by default for every paired phone including existing installs (section 7 decision 2), first-use notice, link-state gating (RTT over 150 ms). | ViewModel and UI tests. | `app/CLAUDE.md` |
| 10 | Hardware acceptance and budgets: measure on the phone and the mini, record in the decision log: Mac final text latency by length (hands-free and push to talk), real-voice WER on a sample of the owner's commands against the zipformer, gemma time to first token with and without a concurrent decode, memory. | `test:hardware` checklist per `latency-budgets.md` section 4. | root, `deploy/CLAUDE.md` |
| 11 | Spikes: hotword support for Parakeet with a real SentencePiece vocabulary (the owner asked for this measurement, section 7 decision 1); optional: Parakeet re-decode partials (shape c), Core ML Parakeet via FluidAudio. | Measured reports only. | root |
| 12 | Phone `numThreads` quick fix (section 6). Independent. | On-device measurement. | voice guide |

Suggested order: 1, then 2 and 5 and 6 in parallel, then 3 and 4, then 7, then 9, then 10; 8, 11 and 12 as capacity allows. 12 can start today.

## 10. Risks

- **Phone CPU.** Opus encoding and an extra upload add phone work while the zipformer and wake word already contend. The `numThreads` fix and the encoder cost measurement (issue 10) address this.
- **Orchestrator streaming.** Today's endpoint buffers the body; changing that touches a tested contract (issue 3).
- **Number and text normalization.** The matcher grammar expects zipformer-style words; a normalizer gap would silently break a fast-path command. Issue 7 tests against the fixtures, and a failed normalization falls back to the phone's text.
- **Unmeasured gemma impact.** Parakeet decode on the Mac's CPU while gemma generates was measured for Parakeet's own time, not for gemma's time to first token. Issue 10 measures it.
- **Measurement conditions.** The mini was shared with other builds during the runs, so absolute numbers should be rerun on a quiet machine during acceptance.
