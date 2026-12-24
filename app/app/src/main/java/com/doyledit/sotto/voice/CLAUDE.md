# Phone voice guide

This guide also covers `ui/voice/`, `assist/`, `WakeWordService.kt` and `WakeWordReArmReceiver.kt`,
which live outside this directory. It holds the phone's voice loop, dictation, wake word, voice match,
assistant overlay, and the voice half of spoken tool confirmation. `app/CLAUDE.md` and the root
`CLAUDE.md` still apply. Paths below are under `app/src/main/java/com/doyledit/sotto/`.

## Voice loop

- On-device STT/TTS (sherpa-onnx) is canonical; the Mac's fused `/v1/voice/turn` is an unused
  fallback. Audio is ephemeral: never persist it.
- `StreamingSpeechSegmenter` hands each completed sentence of the streaming reply to
  `OnDeviceTts.startStreaming`/`submit` as the model generates, so the first words are audible before
  the reply finishes.
- **The loop is half-duplex: the mic is closed while a reply plays.** Listening through sotto's own
  loud `USAGE_ASSISTANT` TTS let the recognizer transcribe it and trip false barge-ins that cut
  replies off (platform AEC is best-effort). Push-to-talk still interrupts by holding the button.
  `BargeInDetector` is kept for a future full-duplex pass (tuning against real echo cancellation is
  `test:hardware`).
- A reply ending in "?" reopens the mic (`phaseAfterReply`); push-to-talk then listens once, hands-free
  style, and closes after 8 s of silence.
- Chat rules for the loop are pure functions in `ui/conversation/VoiceLoopChatRules.kt`: the mic stays
  closed while an opened chat loads (`mayListen`), push-to-talk cannot start then (`mayHoldToTalk`), a
  refused utterance is spoken about (`refusedSpokenTurn`, checked before Thinking so a refused send
  cannot strand the loop), and a line said instead of a reply never reopens the mic for a push-to-talk
  follow-up (`reopensForFollowUp`). Every `dictation.start` goes through `mayListen` or
  `mayHoldToTalk`. The loop waits for a new turn by `ConversationUiState.turnsStarted`, not message
  count, since a gone chat ends a turn with fewer messages than it started with.
- `VoiceEarcon` (a soft Hann-windowed two-note "bloop") plays when the mic is actually capturing
  (`DictationState.capturing`), only on the wake overlay (`overlay`). In-app voice mode was
  opened by a tap, so a chime every hands-free turn would be noise.
- **Turn timing marks live in `rememberVoiceLoop` and change no loop behavior** (diagnostics log,
  `app/CLAUDE.md`). `begin` when the loop opens the mic for a turn or a hold starts (only if the open turn already has a
  transcript or none is open, `isAwaitingSpeech`, so a barge-in starts a fresh turn). For the overlay
  the WAKE stamp is the overlay's mic start, not the spotter firing, so `wakeToMicOpen` excludes the
  service and session start-up; `MIC_OPEN` on
  `DictationState.capturing`; `SPEECH_END` from `OnDeviceDictation.installSpeechEndHook` (hands-free endpoint
  or hold release, before the final text); `FINAL_TRANSCRIPT` just before the send; `FIRST_AUDIO` when
  `tts.isSpeaking` turns on for the reply. A confirmation question owns the mic and TTS while it runs,
  so every mark is skipped while `confirming`, and a question never ends or restarts the turn. A turn
  that never produced a transcript is ended with `discardUnsent`: dropped when the mic had opened
  (silence, mute, a refused utterance), logged as not ok (`OTHER`) when it never opened and is over a second old (a mic still opening on a
  quick tap is dropped). The speech-end hook sits on the shared engine (not the owned view) as a
  `HookStack`: the newest live hook runs, and a loop leaving in any order never clears a newer
  loop's hook or revives a gone one. A loop installs it only while it owns the engine.
- The voice loop is hosted by `rememberVoiceLoop` (shared by `VoiceModeScreen` and `VoiceOverlay`).
- **Quick commands run inside the loop's final-text effect** (design 2026-11-06, `app/CLAUDE.md` Fast
  path). The effect passes `DictationState.rawFull` (the corrected raw transcript, never `finalText`)
  on `Send` and asks `viewModel.fastPathApplies(raw)` before `refusedSpokenTurn`, so a covered request
  skips the offline refusal and is answered on the phone. The ownership, handback and confirmation
  rules are unchanged: only an owner's final reaches this effect, and a covered tool never asks for
  confirmation (`send_sms`, `place_call` and Shizuku tools are vetoed or high risk and stay on the Mac).
- **A phone-handled reply is an ordinary finished assistant message to the reply effect**, so
  `turnsStarted` still gates it. A `ChatMessage.silent` reply (a media key that worked) is never
  spoken: the effect rests, calls `timer.settle()` and the phone has already played
  `VoiceEarcon.playDone`. Any other reply, Mac or phone, first awaits `awaitVoiceLoaded(tts.isLoaded)`
  (3 s bound), because `OnDeviceTts.speak` and `startStreaming` return silently while Kokoro loads and
  a fast reply arrives before it. The overlay builds its own `OnDeviceTts`, so it hits this most.
- **One voice surface owns the dictation engine at a time.** In-app voice mode and the wake overlay can
  both be composed over the one `VoiceEngines.dictation`. `DictationOwnership` (`VoiceEngines.ownership`)
  is a stack: a surface is shown while its lifecycle is at least STARTED (`rememberOwnedDictation`),
  the most recently shown surface owns, and hiding the owner returns ownership to the one shown before
  it. Each loop drives the engine only through its `OwnedDictation`: while it does not own the engine
  its `state` is blank (it never sees a final), `start`/`stop`/`cancel` do nothing (it never opens its
  mic or cancels the owner's capture), its final consumer also checks `dictation.owns` live, its listen
  effect is keyed on `owns` (regaining ownership reopens the mic), and it is not registered as the
  confirmation voice. Every change of owner cancels the engine first, so a capture or an unconsumed
  final never crosses to the next owner. A new voice surface must wrap the engine this way, never
  read `VoiceEngines.dictation` directly. The composer is a member too, shown only while voice mode
  is not up (`rememberOwnedDictation(enabled = !voiceMode)`), so the overlay or voice mode covers it
  and it never drafts their finals or cancels their capture. `WakeWordHandoff` alone watches the
  raw engine, since it needs the real mic state. A surface joins the stack on its
  lifecycle's ON_START and leaves on ON_STOP or ON_DESTROY (`bindDictationOwnership`, a lifecycle
  observer, never a recomposition: the overlay window's recomposer pauses at ON_STOP). The overlay
  host drops to CREATED in `onHide` (`toHidden`), so ownership returns even if the session is kept
  warm. **In-app voice mode and composer dictation therefore stop capturing when the app leaves the
  screen** (Home, another app, screen off): the engine is cancelled at ON_STOP, a composer partial
  is lost, and the voice loop reopens its mic on return.
- **While sotto is off screen the wake listener gets the mic back** (`AppMicPolicy`, driven by
  `WakeWordHandoff` from lifecycle events, since the window recomposer is paused at ON_STOP): with
  the app away (voice mode up or a composer capture just cancelled), it awaits the recorder's
  release (`awaitReleased`, bounded 2 s) and then resumes the listener; with voice mode up it
  resumes only when the wake word is armed. Returning to the screen
  pauses the listener, and the hands-free listen effect awaits its recorder (`beforeCapture`, same
  mutex and 2 s bound as the overlay handoff) before `dictation.start`. The overlay path is
  unchanged: while `overlayActive` the listener stays paused and the overlay loop skips
  `beforeCapture`.
- **A surface rebuilt by a configuration change joins below, not on top.** `show(surface, onTop =
  false)` puts it at the bottom of the stack (the owner only when nothing else is shown) and leaves
  a surface already in the stack where it is. `rememberOwnedDictation` passes it for the first bind
  of an instance whose `rememberSaveable` flag was restored (its first show only; later starts go on
  top; a restore after process death also counts, harmlessly, since no overlay survives it), so a
  recreated in-app surface never takes the engine from a shown overlay, cancels its capture, or pulls its question to the card; it
  reopens its mic when the overlay hides. A later toggle of `enabled` is the owner's own act and
  goes on top as usual.
- **`OwnedDictation.state` follows the engine inline** (an `Unconfined` collector, plus a republish
  after each `start`/`stop`/`cancel`). A mirror that trails by a dispatch made a confirmation's
  `listenOnce` read the pre-start state and settle as silence, denying every spoken confirmation.
  Tests of anything built over it need a dispatching `StandardTestDispatcher` scope, not an
  unconfined one.
- **`OnDeviceDictation` never adopts a cancelled capture.** `CaptureLedger` marks a capture
  discarded per capture, and a discarded capture publishes nothing (partials, final or error). A
  `start` while a live capture runs adopts it (a hot hands-free mic); a `start` while a cancelled
  one is still unwinding is deferred and begins a fresh capture once the recorder is released. A
  `stop` or `cancel` drops a deferred start, so push-to-talk released early leaves no hot mic;
  `stop` also clears the `isListening` that start published, since no capture will. `end` hands a
  deferred start over as a fresh capture that is already running, and `launch` claims it before the
  mic opens, so a `stop` landing between the two discards it and no mic opens; a start queued behind
  that stop gets its own capture. The decisions live in
  `CaptureCoordinator`, which `OnDeviceDictation` delegates to, so the state they publish is tested.

## Spoken tool confirmation

High-risk tools are confirmed out loud when the owner is talking to sotto. An open voice surface
registers a `VoiceConfirmationSession` with `ToolConfirmationController.registerVoice`;
`VoiceSurfaceGate` decides; `SpokenConfirmation` builds the read-back and classifies the answer;
`ToolConfirmationCard` (hosted by `ToolConfirmationHost`) is the fallback. One pending entry resolves
for both paths and the first decision wins (tools.md 3.4). In-app voice mode draws the card over
itself (no second copy). **The wake popup draws it too** (`VoiceOverlay` reads
`ToolConfirmationUiState.pending` or `asking`, the request being asked aloud; Send or Call plus
Cancel, no dialog): a tap and a spoken yes or no resolve the same entry. A declined action is
answered "Okay." by the Mac with no model call (orchestrator guide).

- **Gate.** Spoken only when the request's `turn_id` is one the surface minted for its own spoken
  send and that turn is still running, the surface is visible (lifecycle at least STARTED; for the
  overlay, its session host while shown), unmuted, and the phone is unlocked (`KeyguardManager`).
  Otherwise the card and its tray alert (which needs an unlock).
- **Turn id.** Every spoken send mints a fresh lowercase UUID (`VoiceTurnTracker.begin`, recorded in
  the gate through `VoiceTurnRecorder` before the request goes out) and sends it as `X-Sotto-Turn-Id`
  (only `^[0-9A-Za-z-]{8,64}$`). `ConversationViewModel` mints a UUID for a typed send too (never
  recorded in the gate, so it never speaks a confirmation), and Retry resends the failed turn's id and
  voice flag so the Mac stores the message once. The id is dropped when the turn ends or the
  surface goes away. A Mac that ignores the header stamps ids that never match, so those go to the
  card. Each request is offered to every registered surface, so in-app voice and the overlay each
  speak only their own turn's request. Registration is a stack (most recent
  first; a request goes to the first confirmer whose gate accepts it). Only the
  surface that owns the dictation engine registers, and its gate reads visible only while it owns,
  so a covered surface never asks and its turn's request goes to the card.
- The gate is re-checked on arrival (`VoiceConfirmer.canAsk`, default false so a surface that
  forgets to override it gets the card), before each question (read-back and re-ask), after it plays,
  and once the answer is in. A lock during the listen turns a yes into the card; a no stands (denying
  needs no unlock). Muting, leaving the screen, or screen off (`ScreenOffInterrupts`, registered only
  while a question is live) hands the request to the card (`ask` returns null); so does an interrupt
  watch that cannot register. `withdraw` bumps an epoch read when `ask` is entered (before it waits
  on the session lock), so a withdraw before publish is not lost.
- **A configuration change mid-question (rotation, dark mode, font scale, locale) hands the question
  to the card.** The activity is recreated and in-app voice mode is disposed. `endSurface` calls
  `withdraw()` when `Activity.isChangingConfigurations`, so `ask` returns null and the still-pending
  request stays on `ToolConfirmationCard` (Approve or Deny resolves it once). Any other exit
  (back, leaving voice mode) calls `close()` and denies. `voiceMode` is `rememberSaveable`, so the
  new surface reopens voice mode (building its TTS at once) and draws the one card; the question is
  never re-asked aloud, since the new surface minted no turn id for it. A yes the recognizer had
  already finished and classified before the teardown began can still approve (it is a clear yes to
  the read-back, and the relaunch gives no recomposition to flip the gate first); an answer that
  arrives after the withdraw cannot. A restored `voiceMode` is dropped when `RECORD_AUDIO` is no
  longer granted (`restoredVoiceMode`), since a restore after process death skips the permission
  gate. Deliberately not fixed with `android:configChanges`.
- The read-back is built on the phone (`SpokenConfirmation.readBack`) from the resolved recipient and
  arguments, carried on `ConfirmationRequest.readBack`. It names the real contact, so it is never sent
  to the Mac. **Every question must end on "no"**, so every tail of it classifies as a no: a tail like
  "Send it?" is a complete yes and Bluetooth latency can carry the last half second into the mic.
- **The read-back must never answer itself.** The on-device adapters cancel any capture and await its
  recorder (`DictationEngine.cancel` + `awaitReleased`) before speaking and again before listening,
  because `OnDeviceDictation.start` adopts a capture still running and a hot hands-free mic would
  return the phone's own question. The mic opens only after the question drains plus a 300 ms guard
  (`MIC_GUARD_MS`, injectable as `micGuard`). The session listens up to 8 s and chimes once the mic
  is capturing.
- `SpokenConfirmation.classify` approves only a **plain yes** (every word a yes word or filler;
  "call" is never a yes word, since a call's read-back says "Call ..."). Any negation or hesitation
  word ("not", "wait", "instead", "later") denies. Anything else is asked once more (`reask`, which
  invites only a word the matcher accepts), matched against the same strict words. A second unclear
  answer, silence, a recognizer failure, or the surface closing mid-question denies.
- **TTS drain before the question.** The question cuts the reply's TTS stream only after the
  sentences already queued have played (`OnDeviceTts.speakAndAwait` ends the stream, waits up to 15 s
  for it to drain, then speaks and suspends until heard). The reply after the tool result opens a
  fresh stream, and the phase returns to rest only when the reply is complete, not when the question
  cut the speech.
- **Engines stand down while a question owns them.** The loop's listen effect (which also cancels any
  capture it left live as the question starts speaking), chime, finalText send, follow-up timer, and
  reply speech all stand down, and the surface shows the question as Speaking then Listening. A
  stand-down that is missed lets the loop open the mic under the question.
- Test seams: `ConfirmationSpeech`, `ConfirmationDictation`, `ConfirmationEarcon`,
  `ConfirmationClock`, and `SpeechEngine` / `DictationEngine` under the real adapters (the dictation
  fake models adopt-a-running-capture). The live voice exchange is `test:manual`.

## Dictation biasing (audio.md section 11)

- Greedy decoding heard "text Mom" as "textman", so the recognizer runs `modified_beam_search` (8
  paths, hotword score 2.0) and each capture creates its stream with `createStream(hotwords)` rebuilt
  from the contact book (`ContactSpeechBiasSource`, no model reload).
- Hotwords: `SET A TIMER`/`SET AN ALARM`/`REMIND ME` plus `TEXT`/`CALL`/`SEND A MESSAGE TO` each
  selected contact's **full** name (`HotwordPhrases`). **Never add first-name phrases** (sherpa ends a
  match at a complete phrase, so `TEXT JANE` switches `TEXT JANE DOE` off) and **never boost a bare
  name.**
- Contacts come from `READ_CONTACTS` only (never call log or SMS): all up to 50, else starred by pin,
  then nickname/relation, then sotto's own count of executed texts and calls (`ContactHistoryStore`,
  cleared by Erase everything), capped at 50 (`HotwordContactSelector`). `ContactHistoryStore`
  instances share one lock and never evict the contact just recorded.
- **Three sherpa 1.13.3 gotchas, enforced in `SttDecoding`**: hotwords must be **uppercase**
  (lowercase is silently ignored; accents are folded), `modelingUnit` must be `"bpe"` (the `""`
  default calls `SHERPA_ONNX_EXIT` on the first hotword and kills the app), and **no hotwords under
  greedy search** (null encoder).
- `stt-en/bpe.vocab` is generated by `fetch-sherpa-models.sh` from the model's Apache-2.0 `bpe.model`
  with pinned hashes (not `case-en/bpe.vocab`, a different vocabulary). Without it the phone falls
  back to greedy with no hotwords.
- `TranscriptNameCorrector` does a strict slot-only correction of the final transcript against the whole book (after an exact command, 0.34
  Metaphone+spelling threshold, 3-letter minimum, pronouns untouched, abstains when a rival names someone else). **Only the slot's first
  word is rewritten**, to a one-word name or a first name (`TEXT TOMMY HOW` becomes `TEXT TOM HOW`). **Two-word span correction was removed
  and must not return**: it turned "TEXT BEN CAN YOU" with two Bens into one Ben nobody named; `CALL JOHN SMYTH` stays as heard.
- Edge cases that are by design: a slot whose first word is a saved first name is never corrected (the resolver asks instead). A fused
  `TEXTMAN` is scored whole against `TEXT<name>` and abstains when Dad is in the book too. A fused `CALL` also needs the remainder alone
  within 0.34, or Callahan becomes a call. A failed correction keeps the raw text. Yes/no confirmation captures start with `contactBias =
  false`, so they read no contacts.
- `ContactResolver` widens a one-word match with same-sounding first names and with names it prefixes
  (`mo` asks between Mo and Mom).
- Real-voice accuracy and the extra decode cost on the owner's phone are `test:hardware`.

## Mac upload (`voice/macstt/`, audio.md section 12)

Wired into `OnDeviceDictation` through `MacTranscriber` (`MacStt` builds the graph for `VoiceEngines`), all behind
small interfaces. Raw speech leaves the phone here, so it stays in memory: no file, cache, temp file or platform log (`MacUploadNoDiskGuardTest` scans the package; only `UploadLog` writes,
one content-free `MacUploadEvent` per upload, off the audio thread).

- `OggOpusWriter` frames raw Opus packets as Ogg pages (`OpusHead`, `OpusTags`, then 5 packets or about 100 ms per
  page, EOS on close; `MediaMuxer` needs a file). Granules count 48 kHz samples read from each TOC byte.
- Opus is on: `MacStt.build` passes `MediaCodecOpusEncoder` when `isAvailable()` and warms `probe()` once on the IO
  scope (1 s self-test, 25+ packets). `create()` never blocks (PCM16, reason `probing`, until then). PCM16 is `audio/L16`,
  big-endian, byte-swapped here. No Settings switch forces PCM16 (`preferPcm16` is unwired by design). **Whether GrapheneOS ships the Opus
  encoder is unverified**; no DTX key, so the Mac uses its RMS rule.
- `ActiveCapture.offer` only copies the frame into a queue (5 s cap, else `QUEUE_OVERFLOW`); one worker per
  capture encodes and uploads, so the audio thread never blocks. An encoder exception fails that upload
  (`ENCODER_ERROR`, stream aborted, outcome FAILED, the phone's text wins) and `reportEncoderFailure()` makes later
  captures PCM16 (`encoder_failed`): the request head is already sent. Device tests: `MacOpusUploadInstrumentedTest`.
- `MacAudioUploader.begin(contentType, kind, encoding)` returns null for a `CONFIRMATION` capture (spoken yes/no never
  uploads) and for 30 s after a `503`, else a `MacAudioUpload`. The stream must open within 1 s (`OPEN_TIMEOUT`),
  chunks queue up to 5 s of audio, and one over abandons the upload (`QUEUE_OVERFLOW`, never drop-oldest: a hole decodes
  to wrong text). A link error is `Failed`, no retry. `offer` never blocks.
- `close()` returns `Ok`, `Empty`, `Failed`, `Refused503` or `Cancelled`. Cancelling the coroutine that awaits it (the
  response timeout) cancels the upload, so a late answer is discarded. `cancel()` drops the connection, no terminal
  chunk, no wait. `lastSetupMillis` and `responseLatencyMillis` are never an RTT.
- **Dictation wiring.** `MacDictationFlow` (pure, JVM-tested) is made per capture in `captureLoop`;
  `produceFrames` feeds it mic frames and closes the body when the mic loop ends; `decodeLoop` calls `resolve`.
  `contactBias == false` is the CONFIRMATION kind: no upload. `begin` gates: confirmation, policy, `MacLinkStatus.gate()`,
  uploader refusal (each `skipped_*` or `refused`). `MacTimeout.millis` expiry cancels the upload (`timeout`, no retry,
  late reply dropped). Cancel publishes nothing; every handle is closed in `captureLoop`.
- **RTT and availability**: `SidecarReadyProbe` times `GET /health` (the cheap route, so Mac health work is not in the RTT; it still
  includes the local sidecar handshake) and reads `stt_available` from `GET /health/ready`; `MacLinkStatus` caches it, `MacLinkRefresher` refreshes it at once and every 30 s while an activity is started and the
  policy is on, never in capture start. No sample or one over 60 s old uses 2 x 25 ms; over 150 ms skips.
- **Merge** (`MacTextMerge`): `MacTextNormalizer` makes `rawFull`, the unchanged `SpeechBias.correct` runs on it, and the Mac's punctuation
  and casing are `finalText` with the name rewrite carried onto one token (first letter capital, rest lower: McDonald loses its inner
  capital). The phone's punctuation and truecasing are skipped. Blank or unnormalizable Mac text falls back to the phone's; Mac text alone
  is used when the phone recognizer failed.
- **Name-slot splice** (`TranscriptNameCorrector.nameSlot`): only when the Mac's slot after an exact command names no contact and the phone's
  corrected slot does. The Mac span is bounded by alignment: the one length k (1 to span size + 2) after which the next 2 Mac words equal the
  first 2 of the phone's tail (or the Mac text ends, when the phone's tail is empty). Zero or several k, or a tail that differs (`I'M` vs `I AM`),
  leave the Mac text. Those k words become the phone's resolved words in `rawFull` and `finalText`; no Mac word outside the slot is dropped.
  A slot resolves on a full saved name, nickname or saved first word; a title-led one (`DOCTOR`) only on a full name. Replaced words must be one whole token each (first token's leading and last token's trailing punctuation stay; an equal word stays as written, `Dr.`); a throwing corrector or slot reader keeps the Mac text. A Mac first word that is a saved first word is never spliced.
- `DictationState.macReport` feeds `TurnTimer.noteMacStt` (`mac_stt`, ms, no text); `ComposerDictation` keeps an owner edit.
- **Policy on by default** (`PreferenceMacTranscriptionPolicy`, file `mac_stt_prefs`: `mac_transcription` absent reads on,
  `mac_transcription_notice_seen` default false). UI: Settings "Speech recognition" (`MacTranscriptionSection`); turning it on
  pokes `MacLinkRefresher`. A wipe returns the default and the notice. Unpaired or no `stt_available`: no upload, no probe.

## Wake word

- A phrase-trained openWakeWord model on TFLite behind the `WakeWordEngine` seam.
  `OpenWakeWordEngine` owns the streaming window math (1280-sample hops, 1760-sample melspec input,
  `x/10+2` mel norm, 76-frame embedding window, 16-frame classifier window, warm-up and patience in
  `OwwDetector`); `TfliteOwwRuntime` runs three models from `assets/oww` (melspectrogram and
  speech-embedding front-end, plus the trained `hey_sotto.tflite`).
- TFLite, not onnxruntime: sherpa bundles its own `libonnxruntime.so` with no Java API, so a second
  onnxruntime would ship a duplicate native lib. sherpa's `KeywordSpotter` under-triggered badly on
  device (`SherpaWakeWordEngine` is kept for reference only). Models are gitignored: run
  `app/scripts/fetch-wake-models.sh` (release assets of the tag in `app/wakeword-models.sha256`, every
  SHA-256 verified; the release job runs it too). The training pipeline is in `scripts/wakeword`.
- **`OwwDetector.DEFAULT_THRESHOLD` is 0.30, device-tuned. Do not tidy it.** Across about 30 real
  utterances (normal, quiet, loud, far-field, high/low pitch) peaks ran 0.13 to 0.76 while every
  adversarial near-miss (including "sotto voce") stayed at or below 0.11. 0.30 catches 95% with a
  0.19 margin over the false-positive ceiling. Far-field and very quiet attempts are the residual
  hard case that per-user calibration helps.
- **Scores are logged, the decision is not touched** (diagnostics log, `app/CLAUDE.md`). `WakeWordListener`
  records a `WakeEvent` for an accepted wake, a voice-match rejection (with the gate's `lastScore`),
  and a near miss: a run of hops at or above `OwwDetector.NEAR_MISS_FLOOR` (0.10, so the real 0.13 miss
  and the 0.11 "sotto voce" both show) that ended without firing, at most one per 2 s. The detector
  tracks the run peak beside its decision (`lastRunPeak`, `takeNearMissPeak`); the engine exposes both
  plus `threshold` through default members on `WakeWordEngine`, and an engine that does not score
  records nothing. `record` is non-blocking, so the audio loop never waits on it. The floor only
  chooses what is logged. Threshold, patience, refractory window and the gate's fall-open stay as
  tuned; read the scores before touching any of them. The warm-up counts classifier scores, not frames.
- `WakeWordService` is a `microphone` foreground service, off by default, running a
  `WakeWordListener`, and pre-warms the process-wide `VoiceEngines.dictation` so a spotted wake meets
  an already-loaded STT model.
- **`WakeWordListener.run()` is serialized by a `Mutex`** so a stop-then-start re-arm waits for the
  previous run to release the engine, gate, and recorder instead of being refused and leaving the
  wake word dead.
- The mic is exclusive. `WakeWordHandoff` pauses the loop (awaiting the recorder's release) while
  voice mode or composer dictation captures, and the in-app composer stands down while
  `WakeWord.overlayActive` is set.
- **Re-arm after reboot** (`WakeWordReArmReceiver`, on `BOOT_COMPLETED` and `MY_PACKAGE_REPLACED`; the
  `START_NOT_STICKY` service survives neither): on Android 14+ the platform strips the mic from any
  foreground service started from the background, and holding `ROLE_ASSISTANT` does not lift that. A
  silent restart crash-loops a deaf service (verified on a Pixel 9 Pro). So on 14+ it posts a quiet
  "'Hey sotto' is paused, tap to resume" notification (`WakeWordService.postReArmPrompt`, low
  importance, `AUTO_CANCEL`, a no-op unless `WakeWord.isArmed`) whose tap opens `MainActivity` and
  re-arms from the foreground. Only pre-14 takes the silent `WakeWordService.start` path.
- Spotting in real rooms and always-listening battery cost are `test:hardware`.

## Enrollment and voice match

- `WakeWordEnrollmentScreen` (`WakeWordEnrollmentViewModel`) runs its own capture over a fresh
  `OpenWakeWordEngine` + `MicrophoneFrameSource`, pausing the always-on loop via `pauseAndAwait`.
  Five utterances feed `WakeWordCalibration.recommend` for a per-user `wakeThreshold`.
  `WakeWordStatusScreen` shows and manages it afterwards.
- **Enrollment teardown joins its capture coroutine** before closing the engine/embedder and resuming
  the loop: `engine.accept` has no suspension point, so a bare cancel raced `engine.close` and the
  microphone.
- The speaker embedding (three TFLite runs per utterance) runs on its own coroutine so frame
  collection and the scrolling line never stall. The capture flash fires on
  `EnrollmentSignal.Captured`; the voiceprint follows as `Embedded`, and capture completes on the
  last `Embedded` so distinctiveness sees the whole set.
- **Oscilloscope rendering** (`OscilloscopeGraph`, honors the system remove-animations setting). On a
  120 Hz Pixel a choppy scroll had three unrelated causes: (1) scroll on one continuous
  `withFrameNanos` clock read in the draw, not a per-score animation (scores arrive at ~10 Hz and
  froze it); (2) fast graph data rides its own `StateFlow<GraphFrame>` read in the draw phase, never
  the screen `UiState`, or ten recompositions a second dropped a frame per cycle; (3) the real fix was
  `Modifier.preferredFrameRate(120f)`, since an LTPO display **caps a small animation at 60 Hz**.
- Voice match is a personalization gate, not authentication (a short phrase is replayable); the
  per-use tool-consent layer is the real gate, and the UI says so.
- The model is a **text-dependent** GE2E d-vector trained on synthetic "Hey sotto" on the device's own
  32-bin melspectrogram front-end (`hey_sotto_speaker.tflite`, `TfliteSpeakerEmbedder`: fixed
  147-frame window, phrase at the end). A text-independent model (CAM++) was about 17% EER on a 0.8 s
  phrase (`scripts/wakeword/voicematch_*`).
- **Do not bake real-world augmentation into the model.** It scored better on synthetic speakers and
  worse on a real owner (it smooths away speaker detail). Robustness belongs at enrollment: each
  utterance is embedded clean plus two cheap augmented variants (`EnrollmentAugmenter`).
- **Set scoring, not one averaged voiceprint**: averaging noisy copies drags the centroid off the
  owner and rejects them in a quiet room. The set is sealed by `VoiceprintVault` (VPS1 blob, storekey
  `KeyWrapper` scheme, never sent to the Mac). A gitignored reference bank (`voicematch_refs.bin`,
  `ReferenceBank`) drives the strength readout (`VoiceDistinctivenessAssessor`) and a per-user
  `speakerThreshold` at ~1% false accept.
- At runtime `SpeakerVerifyingGate` (behind `WakeGate`) re-embeds a rolling ~1.5 s raw-audio ring
  (ephemeral) on a detection and suppresses the wake unless the max cosine over the set clears
  `speakerThreshold`. A rejection does not consume the refractory window. **The gate falls open on
  any missing model, voiceprint, or embedding, or a thrown embedding**: an inference error must let
  the wake through, never unwind the loop and disable the wake word.
- Speaker-threshold tuning in real rooms is `test:hardware`; enrollment rendering is `test:manual`.

## Assistant role and wake overlay

- The app claims `ROLE_ASSISTANT` via `SottoVoiceInteractionService` (plus its session service and
  `SottoRecognitionService`, which the platform descriptor requires and which declines every system
  recognition request). An assist gesture latches an `AssistInvocations` entry in `MainActivity` that
  `AssistHandoff` turns into voice mode (one claim, freshness-bounded, same path as a wake).
- Holding the role lets `OnDeviceTts` route replies as `USAGE_ASSISTANT` (else `USAGE_MEDIA`, since
  the mixer mutes assistant audio for a non-assistant app) and lets the wake service draw the overlay
  from the background.
- A background wake calls `SottoVoiceInteractionService.showSession()`; a bare `startActivity` is
  refused by the background-activity-start rules. The session overrides `onCreateContentView()` to
  host a `ComposeView` running the shared `rememberVoiceLoop` (`VoiceOverlay`); an empty content view
  makes it bounce to `startActivity`. `VoiceOverlaySessionHost` supplies the lifecycle, ViewModelStore
  and SavedState owners a `ComposeView` needs outside an activity.
- The recognizer is the warm `VoiceEngines.dictation`. The ~330 MB `OnDeviceTts` is session-owned and
  released on teardown (holding it warm costs far more than it saves).
- **Teardown is in `onHide`, not only `onDestroy`.** The platform keeps a session warm and hides it
  without destroying. Release the mic and resume the always-on listener in `onHide`, then `finish()`;
  free TTS in `onDestroy`. Leaving it to `onDestroy` left the wake word dead after the first use.
- **The mic handoff awaits both edges** (`WakeWord.acquireForOverlay` / `releaseForOverlay`, on a
  process-scoped coroutine so a release completes as the session is destroyed). On show, pause the
  listener and wait for its recorder to close before the overlay captures. On teardown, wait for the
  overlay's recorder to close (`OnDeviceDictation.awaitReleased` joins the capture job, because
  `cancel()` flips the state flag before the async release) before resuming the listener. Resuming
  early reopened the wake mic, threw "microphone unavailable" in `MicrophoneFrameSource`, and made the
  loop `stopSelf()`. Both waits are bounded by 2 s and proceed on expiry.
- `acquireForOverlay` sets `WakeWord.overlayActive` at once so the in-app `WakeWordHandoff` stands
  down instead of resuming the loop onto the overlay's mic; the wake latch is not signalled, so no
  second in-app voice mode opens for one phrase.
- **The overlay listens the moment it opens, in either input mode** (`rememberVoiceLoop(overlay = true)`;
  `openingPhase`, `opensAsOneShotListen`). Every listen inside the popup is hands-free whatever the
  input mode (opening, a follow-up after every reply via `reopensForFollowUp(popup = true)`, the
  confirmation answer) and closes after the follow-up silence window, back to the button. That
  button is a tap, never a hold (`tapsToTalk`: "Tap to talk", `start(handsFree = true)`). Input mode
  governs in-app voice mode and the chat mic only. The assist gesture lands in the
  same session, so it behaves the same. In-app voice mode keeps its mode's resting state (a tap opened it).
- **Nothing in the session UI may be a `Dialog`.** The session's window context is type 2031 and a
  `ModalBottomSheet`, `AlertDialog`, `DropdownMenu` or `Popup` opens a type 2 window, which crashes with
  "Window type mismatch". The overlay's gear swaps the controls for the settings panel drawn in its own
  window (`VoiceSettingsPanel`); only in-app voice mode uses the sheet. `VoiceOverlayNoDialogTest` fails
  on a dialog token in the overlay, settings form or `assist/` files.
- **A session window cannot request a permission, and `startAssistantActivity` hides the session.**
  A name lookup without `READ_CONTACTS`, or a resolved call without `CALL_PHONE`, makes the popup launch
  `ContactsPermissionActivity` or `CallPermissionActivity` (`PermissionRequestActivity`: translucent, records
  a "don't ask again"), which reopens the popup on return; the new popup reads the kind's `takeReturned` and
  shows the banner (Allow, or Open settings through the session). The refused turn is not resumed: say it again.
- Open gap: no overlay over the lock screen (`supportsLaunchVoiceAssistFromKeyguard="false"`). Exact
  recorder open/close latency on real hardware is `test:hardware`. Reinstalling the app drops the VIS
  binding, so re-grant the assistant role when testing on a device.

## Keeping this file current

Edit this file in the same PR as the code it describes. Replace stale lines rather than appending
new ones. Record current behavior and traps, not history, and keep the file under 400 lines.
