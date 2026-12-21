// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import android.util.Log
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.MicOff
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.doyledit.sotto.WakeWordService
import com.doyledit.sotto.chat.ConversationIntent
import com.doyledit.sotto.chat.ConversationViewModel
import com.doyledit.sotto.chat.Role
import com.doyledit.sotto.diagnostics.TurnMode
import com.doyledit.sotto.diagnostics.TurnStage
import com.doyledit.sotto.ui.a11y.SpokenText
import com.doyledit.sotto.ui.a11y.announces
import com.doyledit.sotto.ui.a11y.decorative
import com.doyledit.sotto.ui.tools.ToolConfirmationHost
import com.doyledit.sotto.voice.ConfirmationVoiceState
import com.doyledit.sotto.voice.OnDeviceDictation
import com.doyledit.sotto.voice.OnDeviceTts
import com.doyledit.sotto.voice.StreamingSpeechSegmenter
import com.doyledit.sotto.voice.VoiceEarcon
import com.doyledit.sotto.voice.VoiceInputMode
import com.doyledit.sotto.voice.VoicePreferences
import com.doyledit.sotto.voice.VoicePreferencesStore
import com.doyledit.sotto.voice.WakeWord
import com.doyledit.sotto.voice.awaitVoiceLoaded
import kotlinx.coroutines.delay

/** The stages of a voice turn. Idle is the resting state in push-to-talk (awaiting a hold). */
internal enum class VoicePhase { Idle, Listening, Thinking, Speaking }

/** What the voice screen shows this frame. */
internal data class VoiceModeUi(
    val phase: VoicePhase,
    val mode: VoiceInputMode,
    val level: Float,
    val partial: String,
    val muted: Boolean,
    val loadingChat: Boolean = false,
    val tapToTalk: Boolean = false,
)

/** The voice screen's user actions. */
internal data class VoiceModeActions(
    val onToggleMute: () -> Unit,
    val onOpenSettings: () -> Unit,
    val onExit: () -> Unit,
    val onHoldStart: () -> Unit,
    val onHoldEnd: () -> Unit,
    val onTapToTalk: () -> Unit = {},
)

/**
 * The on-device voice loop, shared by the full-screen in-app [VoiceModeScreen] and the
 * background wake overlay ([VoiceOverlay], issue #388). It is the design's "Hey sotto" loop
 * (modelled on the Claude app's voice mode): it listens on-device, sends a finished utterance
 * to the Mac as a normal chat turn, then speaks the reply with the chosen Kokoro voice and
 * listens again, all without touching the network for speech.
 *
 * The reply is spoken sentence by sentence as it streams in ([StreamingSpeechSegmenter]
 * feeding [OnDeviceTts.startStreaming]), so the first words are audible while the model is
 * still generating rather than after the whole reply lands.
 *
 * Two modes (from the settings gear): hands-free finalizes on a pause and loops; push-to-
 * talk listens only while a button is held, except that a reply ending in a question ("Mobile or
 * home?") reopens the mic once so it can be answered without a tap. The loop is half-duplex: the
 * mic is closed while a reply plays so the recognizer never transcribes sotto's own voice (which
 * tripped a false barge-in), then reopens for the next turn. In push-to-talk, holding the button
 * during a reply still interrupts it.
 *
 * While the loop is open (and not muted) it registers a [VoiceConfirmationSession] with the tool
 * loop's [com.doyledit.sotto.tools.ToolConfirmationController], so a high-risk tool the owner
 * asked for out loud ("text Mom that I'm on my way home") is confirmed out loud rather than with
 * a card nobody is looking at (docs/specs/tools.md section 3.4). While that question owns the
 * voice and the mic, the loop's own listening, chime, and reply speech stand down, and the
 * surface shows the question's speaking and listening as its own phases. Leaving the loop closes
 * the session, which denies a question still waiting for its answer.
 *
 * This composable owns all the loop state and effects and renders the settings sheet (which is
 * bound to that state), then returns the current [VoiceModeUi] and [VoiceModeActions] for the
 * caller to draw however it likes. It does not draw the voice UI itself, so the same loop backs
 * both a full screen and a compact overlay with no duplicated behavior.
 *
 * Arguments:
 *     viewModel: The shared conversation engine; voice turns are ordinary chat turns.
 *     sharedDictation: The process-wide on-device recognizer. The loop drives it only while this
 *         surface owns it (the most recently shown voice surface does; see [rememberOwnedDictation]).
 *     tts: The on-device Kokoro voice that speaks replies.
 *     onExit: Leave the voice surface (a Close tap; the caller decides what that means).
 *     overlay: Whether this is the wake overlay, opened by "Hey sotto" or an assist gesture with no
 *         tap. It listens at once in either input mode, chimes when the mic opens, and returns
 *         its settings as [VoiceLoopState.settings] to draw in its own window, because a
 *         `ModalBottomSheet` is a `Dialog` and crashes in the session window (type 2031).
 */
@OptIn(ExperimentalMaterial3Api::class)
@Suppress("LongMethod", "CyclomaticComplexMethod")
@Composable
internal fun rememberVoiceLoop(
    viewModel: ConversationViewModel,
    sharedDictation: OnDeviceDictation,
    tts: OnDeviceTts,
    onExit: () -> Unit,
    overlay: Boolean = false,
): VoiceLoopState {
    val context = LocalContext.current
    // Per-turn timing for the diagnostics log (issue #464). Marks carry no text and no ids.
    val timer = viewModel.turnTimer
    val turnMode = if (overlay) TurnMode.VOICE_OVERLAY else TurnMode.VOICE_APP
    // The recognizer is shared with every other voice surface; only the one shown last owns it
    // (issue #440). A covered surface hears nothing and opens no mic.
    val dictation = rememberOwnedDictation(sharedDictation)
    val owns by dictation.owning.collectAsStateWithLifecycle()
    val prefsStore = remember { VoicePreferencesStore.forContext(context) }
    val wakeWord = remember(context) { WakeWord.getInstance(context) }
    val dictationState by dictation.state.collectAsStateWithLifecycle()
    val chatState by viewModel.state.collectAsStateWithLifecycle()
    val speaking by tts.isSpeaking.collectAsStateWithLifecycle()
    val preferences by prefsStore.state.collectAsStateWithLifecycle()
    val handsFree = preferences.mode == VoiceInputMode.HANDS_FREE
    var phase by remember { mutableStateOf(openingPhase(overlay, handsFree)) }
    var muted by remember { mutableStateOf(false) }
    var showSettings by remember { mutableStateOf(false) }
    // A reply is being handed to TTS this turn (guards against re-speaking a finished reply).
    var ttsTurnActive by remember { mutableStateOf(false) }
    // The conversation's turn count when the current turn was sent. The collected chat state
    // lags the send by a frame, so this tells the feed effect to ignore the previous,
    // already-spoken reply until the state shows the new turn. A count rather than the message
    // count, because a turn can end with fewer messages than it started with: a chat the Mac
    // no longer has clears the transcript (issue #444).
    var turnBaseline by remember { mutableStateOf(0) }
    // A streaming TTS session is currently open.
    var streamingTts by remember { mutableStateOf(false) }
    val segmenter = remember { StreamingSpeechSegmenter() }
    val restPhase = if (handsFree) VoicePhase.Listening else VoicePhase.Idle
    // Push-to-talk reopened the mic once: the popup's opening listen, or a follow-up after a reply
    // (every reply in the popup, a question elsewhere). Both are hands-free and end on silence.
    var followUp by remember { mutableStateOf(opensAsOneShotListen(overlay, handsFree)) }
    val spoken = rememberSpokenConfirmation(dictation, tts, prefsStore, muted, owns)
    val confirmation = spoken.session
    val confirmState by confirmation.state.collectAsStateWithLifecycle()
    // A spoken tool confirmation owns the voice and the mic right now.
    val confirming = confirmState != ConfirmationVoiceState.IDLE
    // The dictation engine is shared with the confirmation question, so its speech-end callback
    // reads this through a holder rather than a stale capture.
    val confirmingNow by rememberUpdatedState(confirming)
    // The hook lives on the shared engine (the owned view has none) and only while this surface
    // owns it, so a covered surface never takes the newest-hook slot from the owner.
    DisposableEffect(sharedDictation, owns) {
        val remove =
            if (owns) {
                sharedDictation.installSpeechEndHook { if (!confirmingNow) timer.mark(TurnStage.SPEECH_END) }
            } else {
                {}
            }
        onDispose(remove)
    }
    // A chat opened from the drawer is still loading: the conversation cannot take a turn yet,
    // so the mic stays closed until it can (issue #444).
    val chatLoading = chatState.loadingChatId != null
    // Say a short line in place of a reply (a refused turn, a chat gone from the Mac). The
    // loop shows Speaking while it plays, and returns to rest when it ends, exactly as after a
    // reply, so hands-free does not reopen the mic over sotto's own voice.
    // Whether the speech now playing is the conversation's reply, as opposed to a line said
    // in place of one. Only a reply can reopen the mic for a push-to-talk follow-up.
    var speakingReply by remember { mutableStateOf(false) }
    val sayInstead: (String) -> Unit = { line ->
        speakingReply = false
        tts.speak(line, preferences.speakerId, preferences.speed)
        phase = VoicePhase.Speaking
    }

    // Switching mode resets to that mode's resting state.
    // The first run is the surface opening, which keeps its opening phase (the overlay listens at
    // once); a later change of mode rests.
    var firstMode by remember { mutableStateOf(true) }
    LaunchedEffect(preferences.mode) {
        tts.stop()
        dictation.cancel()
        timer.discardUnsent()
        streamingTts = false
        ttsTurnActive = false
        phase = if (firstMode) openingPhase(overlay, handsFree) else restPhase
        firstMode = false
    }

    // Keep the mic live only while it is the user's turn to speak (Listening). sotto is
    // half-duplex on purpose: leaving the mic open through its own reply let the recognizer
    // transcribe the TTS (platform echo cancellation is best-effort and does not fully remove
    // the assistant's own loud voice), which tripped barge-in and cut the reply off as it started
    // to speak. The reply now plays uninterrupted, then the mic reopens for the next turn. Off
    // when muted or in settings.
    LaunchedEffect(handsFree, phase, muted, showSettings, confirming, chatLoading, owns) {
        // Another surface owns the engine: leave its mic alone. Regaining it re-keys this effect,
        // which reopens the mic if the loop is listening.
        if (!owns) return@LaunchedEffect
        if (confirming) {
            // A question is starting: close any capture this loop left live, so it cannot hear
            // the read-back and hand it back as the answer. Only while the question is still
            // speaking: once it listens, the capture is the question's own.
            if (confirmation.state.value == ConfirmationVoiceState.SPEAKING) dictation.cancel()
            return@LaunchedEffect
        }
        if (!handsFree && !followUp) return@LaunchedEffect
        if (mayListen(muted, showSettings, phase, chatLoading)) {
            if (!dictationState.isListening) {
                if (!timer.isAwaitingSpeech) timer.begin(turnMode)
                // Take the mic from the wake listener first and wait for its recorder to close
                // (the overlay already did, for its own loop): returning to the screen reopens
                // this mic right after the listener was given it.
                wakeWord.appMic.beforeCapture(overlayActive = wakeWord.overlayActive.value)
                dictation.start(handsFree = true)
            }
        } else if (dictationState.isListening) {
            dictation.cancel()
            timer.discardUnsent()
        }
    }

    // The mic is hot: the first stamp after the turn began. A confirmation question's own capture
    // is not this turn's mic.
    LaunchedEffect(dictationState.capturing) {
        if (dictationState.capturing && !confirming) timer.mark(TurnStage.MIC_OPEN)
    }

    // The reply's first spoken audio. The confirmation question speaks too, and is not the reply.
    LaunchedEffect(speaking) {
        if (speaking && !confirming && speakingReply) timer.mark(TurnStage.FIRST_AUDIO)
    }

    // A soft chime the instant the mic actually goes hot (capture began, past the model-load and
    // mic hand-off delay a wake incurs), so the user knows when sotto can hear them. Only on the
    // wake overlay: in-app voice mode was opened by a deliberate tap, so its onset is not in doubt
    // and a chime every hands-free turn would just be noise.
    LaunchedEffect(overlay, dictationState.capturing) {
        // A confirmation question plays its own chime as it starts listening. A push-to-talk
        // follow-up the owner did not open by hand chimes too, so they know the mic is open.
        val wanted = overlay || followUp
        if (wanted && dictationState.capturing && !confirming) VoiceEarcon.playListening()
    }

    // The question cut the reply's speech stream to speak; whatever the reply says after the tool
    // result ("Sent.") opens a fresh one.
    LaunchedEffect(confirming) {
        if (confirming) streamingTts = false
    }

    // A push-to-talk follow-up nobody answers closes again rather than holding the mic open.
    // Keyed on confirming too, so its cancel can never land on a confirmation question's listen.
    LaunchedEffect(followUp, phase, dictationState.partialText.isBlank(), confirming) {
        val waiting = followUp && phase == VoicePhase.Listening && dictationState.partialText.isBlank()
        if (!waiting || confirming) return@LaunchedEffect
        delay(FOLLOW_UP_SILENCE_MS)
        dictation.cancel()
        timer.discardUnsent()
        followUp = false
        phase = VoicePhase.Idle
    }

    // A spoken turn ends when its reply completes or fails, on a barge-in, or on a mode switch
    // (each clears ttsTurnActive); its id is dropped then, so a confirmation the Mac sends for it
    // later goes to the card. Leaving the surface ends it too (rememberSpokenConfirmation).
    LaunchedEffect(ttsTurnActive) {
        if (!ttsTurnActive) spoken.turns.end()
    }

    // A finished utterance becomes a chat turn.
    LaunchedEffect(dictationState.finalText) {
        val text = dictationState.finalText
        // An answer to a confirmation question is the question's, never a new chat turn.
        // Only the owner's finals are this loop's: a covered surface never turns another's speech
        // into a chat turn (issue #440).
        val hearsIt = dictation.owns && !confirming
        if (hearsIt && phase == VoicePhase.Listening && !text.isNullOrBlank()) {
            followUp = false
            val draft = viewModel.state.value.input
            val raw = dictationState.rawFull
            viewModel.onIntent(ConversationIntent.InputChanged(text))
            // Ask before committing to Thinking: a send the conversation refuses (offline with
            // no phone model, or a chat that began loading a frame ago) starts no turn, and a
            // loop waiting for one would sit in Thinking for good. Say why, and leave the
            // owner's typed draft as it was.
            // The phone's quick commands run before that refusal, so a timer works with no Mac and no
            // phone model. The fast path is asked only when the send would be refused; a
            // transcript it will not take falls through unchanged.
            // The stage is stamped only after the refusal: discardUnsent drops a turn that has no
            // final transcript, and a refused utterance must leave no open turn behind.
            refusalUnlessQuick(viewModel.state.value) { viewModel.fastPathApplies(raw) }?.let { line ->
                Log.i(VOICE_TAG, "utterance refused: $line")
                viewModel.onIntent(ConversationIntent.InputChanged(draft))
                timer.discardUnsent()
                sayInstead(line)
                return@LaunchedEffect
            }
            timer.mark(TurnStage.FINAL_TRANSCRIPT)
            dictationState.macReport?.let { timer.noteMacStt(it.outcome, it.waitMillis, it.responseMillis) }
            Log.i(VOICE_TAG, "utterance -> send (${text.length} chars)")
            phase = VoicePhase.Thinking
            segmenter.reset()
            turnBaseline = viewModel.state.value.turnsStarted
            ttsTurnActive = true
            // A fresh id per spoken turn, recorded before the request goes out, so a confirmation
            // the Mac stamps with it is this surface's to ask out loud (tools.md section 3.4).
            viewModel.onIntent(
                ConversationIntent.Send(voice = true, turnId = spoken.turns.begin(), rawTranscript = raw),
            )
        }
    }

    // Speak the reply sentence by sentence as it streams in, so the first words are audible
    // while the model is still generating (the design's core latency trick).
    val assistantMessage = chatState.messages.lastOrNull { it.role == Role.Assistant }
    val assistantReply = assistantMessage?.content
    // A phone-handled media key already played its earcon; its text is stored but never spoken.
    val replyIsSilent = assistantMessage?.silent == true
    LaunchedEffect(
        ttsTurnActive,
        chatState.turnsStarted,
        chatState.messages.size,
        assistantReply,
        chatState.isStreaming,
        chatState.error,
        confirming,
    ) {
        // Hold the reply while a confirmation question is speaking or listening; it resumes, in a
        // fresh stream, once the question is answered.
        if (!ttsTurnActive || confirming) return@LaunchedEffect
        // Wait until the state shows the new turn: the collected state lags the send, so on
        // the first frame it still shows the previous, already-spoken reply.
        if (chatState.turnsStarted <= turnBaseline) return@LaunchedEffect
        if (chatState.error != null) {
            if (streamingTts) tts.stop()
            streamingTts = false
            ttsTurnActive = false
            // A chat gone from the Mac is said out loud, since voice mode shows no banner and
            // the words were not sent; other failures return to rest quietly, as before.
            spokenFailure(chatState.error)?.let(sayInstead) ?: run { phase = restPhase }
            return@LaunchedEffect
        }
        val reply = assistantReply ?: return@LaunchedEffect
        if (replyIsSilent) {
            ttsTurnActive = false
            phase = restPhase
            timer.settle()
            return@LaunchedEffect
        }
        if (!streamingTts) {
            // A phone-handled reply is ready long before the Kokoro voice may be: wait for it
            // (bounded) rather than let the silent start drop the reply.
            awaitVoiceLoaded(tts.isLoaded)
            speakingReply = true
            tts.startStreaming(preferences.speakerId, preferences.speed)
            streamingTts = true
        }
        val complete = !chatState.isStreaming
        val fresh = if (complete) segmenter.flush(reply) else segmenter.accept(reply)
        fresh.forEach { tts.submit(it) }
        if (fresh.isNotEmpty() && phase == VoicePhase.Thinking) phase = VoicePhase.Speaking
        if (complete) {
            Log.i(VOICE_TAG, "reply complete -> draining TTS (${reply.length} chars)")
            tts.endStreaming()
            streamingTts = false
            ttsTurnActive = false
            // Nothing was ever spoken (a blank reply never left Thinking): rest, no Speaking blip.
            if (phase == VoicePhase.Thinking) {
                phase = restPhase
                timer.settle()
            }
        }
    }

    // Speech finished: back to rest, which reopens the mic for the next turn in hands-free via
    // the listen effect above. Only once the reply is complete: a confirmation question cuts the
    // reply's speech mid-turn, which is not the end of the reply. A reply that asked something
    // reopens the mic in push-to-talk too, for one answer.
    LaunchedEffect(speaking, phase, ttsTurnActive, confirming) {
        val replyHeard = !speaking && !ttsTurnActive && !confirming
        if (phase == VoicePhase.Speaking && replyHeard) {
            streamingTts = false
            timer.settle()
            // Push-to-talk has no mute, so only the open settings sheet holds the follow-up off.
            // A line said instead of a reply never reopens it, and the follow-up obeys the same
            // rule a push-to-talk hold does (no confirmation, no chat still loading).
            val heardAReply = speakingReply
            speakingReply = false
            if (reopensForFollowUp(
                    assistantReply.orEmpty(),
                    handsFree,
                    heardAReply,
                    showSettings,
                    confirming,
                    chatLoading,
                    popup = overlay,
                )
            ) {
                followUp = true
                if (!timer.isAwaitingSpeech) timer.begin(turnMode)
                dictation.start(handsFree = true)
                phase = VoicePhase.Listening
            } else {
                phase = restPhase
            }
        }
    }

    // Whoever owns the engines (the screen behind the in-app path, the session behind the
    // overlay) keeps them loaded; leaving the loop stops the mic and any speech but does not
    // release the models, so re-entry is instant.
    DisposableEffect(Unit) {
        onDispose {
            dictation.cancel()
            tts.stop()
            timer.discardUnsent()
            timer.settle()
        }
    }

    // A confirmation question shows as sotto speaking, then as listening for the answer.
    val shownPhase =
        when (confirmState) {
            ConfirmationVoiceState.SPEAKING -> VoicePhase.Speaking
            ConfirmationVoiceState.LISTENING -> VoicePhase.Listening
            // While an opened chat loads the mic is closed, so the loop shows it is busy.
            ConfirmationVoiceState.IDLE ->
                if (chatLoading && phase == VoicePhase.Listening) VoicePhase.Thinking else phase
        }
    val ui =
        VoiceModeUi(
            shownPhase,
            preferences.mode,
            dictationState.level,
            dictationState.partialText,
            muted,
            loadingChat = chatLoading,
            tapToTalk = tapsToTalk(overlay, handsFree),
        )
    val actions =
        VoiceModeActions(
            onToggleMute = { muted = !muted },
            onOpenSettings = { showSettings = true },
            onExit = onExit,
            onHoldStart = {
                // Holding to talk also barges in on a playing reply, but not on a confirmation
                // question, which is waiting for a spoken answer of its own.
                if (mayHoldToTalk(handsFree, confirming, phase, chatLoading)) {
                    if (phase == VoicePhase.Speaking) {
                        tts.stop()
                        streamingTts = false
                        ttsTurnActive = false
                    }
                    phase = VoicePhase.Listening
                    if (!timer.isAwaitingSpeech) timer.begin(turnMode)
                    dictation.start(handsFree = false)
                }
            },
            onHoldEnd = {
                if (!handsFree && !confirming && phase == VoicePhase.Listening) dictation.stop()
            },
            // The popup's button: the same hands-free listen a follow-up opens, so it ends on silence.
            onTapToTalk = {
                if (mayHoldToTalk(handsFree, confirming, phase, chatLoading)) {
                    if (phase == VoicePhase.Speaking) {
                        tts.stop()
                        streamingTts = false
                        ttsTurnActive = false
                    }
                    followUp = true
                    phase = VoicePhase.Listening
                    if (!timer.isAwaitingSpeech) timer.begin(turnMode)
                    dictation.start(handsFree = true)
                }
            },
        )

    val applyPreferences: (VoicePreferences) -> Unit = { updated ->
        prefsStore.update(updated)
        // Apply the wake-word toggle from here, a foreground screen: a microphone
        // foreground service may only be started while the app is visible.
        if (updated.wakeWord) WakeWordService.start(context) else WakeWordService.stop(context)
    }
    // Play a random sample phrase in the tapped voice so the user can compare.
    val previewVoice: (Int) -> Unit = { speakerId -> tts.speak(VOICE_SAMPLES.random(), speakerId, preferences.speed) }
    if (showSettings && !overlay) {
        ModalBottomSheet(
            onDismissRequest = { showSettings = false },
            sheetState = rememberModalBottomSheetState(),
        ) {
            VoiceSettingsSheet(preferences, applyPreferences, previewVoice)
        }
    }

    val settings =
        if (showSettings && overlay) {
            VoiceSettingsPanel(preferences, applyPreferences, previewVoice) { showSettings = false }
        } else {
            null
        }
    return VoiceLoopState(ui, actions, settings)
}

/** The current voice-loop frame handed back by [rememberVoiceLoop] for a surface to draw. */
internal data class VoiceLoopState(
    val ui: VoiceModeUi,
    val actions: VoiceModeActions,
    val settings: VoiceSettingsPanel? = null,
)

/** The overlay's voice settings, drawn inside its own window (no dialog) while the gear is open. */
internal class VoiceSettingsPanel(
    val preferences: VoicePreferences,
    val onChange: (VoicePreferences) -> Unit,
    val onPreviewVoice: (Int) -> Unit,
    val onClose: () -> Unit,
)

/**
 * Full-screen voice conversation (the design's "Hey sotto" loop). Runs the shared
 * [rememberVoiceLoop] and draws it edge to edge. Voice and text share the same
 * [ConversationViewModel].
 *
 * A high-risk confirmation is normally asked out loud here; while the mic is muted it falls back
 * to the card, which this screen draws over itself, since it covers the conversation screen that
 * would otherwise host it.
 */
@Composable
fun VoiceModeScreen(
    viewModel: ConversationViewModel,
    dictation: OnDeviceDictation,
    tts: OnDeviceTts,
    onExit: () -> Unit,
) {
    val loop = rememberVoiceLoop(viewModel, dictation, tts, onExit)
    Box(modifier = Modifier.fillMaxSize()) {
        VoiceModeContent(ui = loop.ui, actions = loop.actions)
        ToolConfirmationHost(modifier = Modifier.align(Alignment.TopCenter).systemBarsPadding())
    }
}

@Composable
private fun VoiceModeContent(
    ui: VoiceModeUi,
    actions: VoiceModeActions,
) {
    Surface(color = MaterialTheme.colorScheme.surface, modifier = Modifier.fillMaxSize()) {
        Column(
            modifier = Modifier.fillMaxSize().systemBarsPadding().padding(32.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Box(modifier = Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.Center) {
                // The visualizer restates the phase and the mic level that the caption below
                // already speaks; as a reader stop it would only be a second copy of the same fact.
                VoiceVisualizer(phase = ui.phase, level = ui.level, modifier = Modifier.decorative())
            }
            // The caption is the whole state machine made visible (listening, thinking,
            // speaking, muted, and the words heard so far). Nothing else on this screen says
            // where the turn is, so it is announced on every change rather than waited for.
            Text(
                text = caption(ui),
                style = MaterialTheme.typography.titleMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = TextAlign.Center,
                modifier =
                    Modifier
                        .fillMaxWidth()
                        .padding(bottom = 40.dp)
                        .announces(spokenCaption(ui), assertive = true),
            )
            VoiceModeControls(ui = ui, actions = actions)
        }
    }
}

/**
 * The compact bottom-anchored overlay body (issue #388): a tap-away scrim above a bottom sheet
 * carrying a small orb, the caption, and the same controls. Drawn in the assistant session
 * window over whatever app is on screen, so it fills the window but only the sheet is opaque.
 */
@Composable
internal fun VoiceOverlayContent(
    ui: VoiceModeUi,
    actions: VoiceModeActions,
    settings: VoiceSettingsPanel? = null,
    notices: PopupNotices = PopupNotices(),
) {
    Column(modifier = Modifier.fillMaxSize()) {
        // The scrim over the app behind: a light dim, and a tap anywhere off the sheet
        // dismisses the overlay.
        Box(
            modifier =
                Modifier
                    .weight(1f)
                    .fillMaxWidth()
                    .background(MaterialTheme.colorScheme.scrim.copy(alpha = SCRIM_ALPHA))
                    .pointerInput(Unit) { detectTapGestures(onTap = { actions.onExit() }) },
        )
        Surface(
            color = MaterialTheme.colorScheme.surface,
            shape = RoundedCornerShape(topStart = 28.dp, topEnd = 28.dp),
            tonalElevation = 3.dp,
            modifier = Modifier.fillMaxWidth(),
        ) {
            if (settings != null) {
                OverlaySettingsPanel(settings)
            } else {
                Column(
                    modifier =
                        Modifier
                            .fillMaxWidth()
                            .navigationBarsPadding()
                            .padding(horizontal = 24.dp, vertical = 20.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                ) {
                    PopupNoticeColumn(notices)
                    VoiceVisualizer(
                        phase = ui.phase,
                        level = ui.level,
                        size = OVERLAY_ORB_SIZE,
                        modifier = Modifier.decorative(),
                    )
                    Spacer(modifier = Modifier.height(16.dp))
                    Text(
                        text = caption(ui),
                        style = MaterialTheme.typography.titleMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        textAlign = TextAlign.Center,
                        modifier =
                            Modifier
                                .fillMaxWidth()
                                .padding(bottom = 20.dp)
                                .announces(spokenCaption(ui), assertive = true),
                    )
                    VoiceModeControls(ui = ui, actions = actions)
                }
            }
        }
    }
}

/**
 * The overlay's voice settings, drawn in the session's own window. Not a `ModalBottomSheet`: a sheet
 * opens a `Dialog`, which the session's voice-interaction window context (type 2031) refuses.
 */
@Composable
private fun OverlaySettingsPanel(settings: VoiceSettingsPanel) {
    Column(
        modifier =
            Modifier
                .fillMaxWidth()
                .navigationBarsPadding()
                .verticalScroll(rememberScrollState())
                .padding(bottom = 12.dp),
    ) {
        VoiceSettingsSheet(settings.preferences, settings.onChange, settings.onPreviewVoice)
        TextButton(
            onClick = settings.onClose,
            modifier = Modifier.align(Alignment.End).padding(end = 12.dp),
        ) { Text("Done") }
    }
}

@Composable
private fun VoiceModeControls(
    ui: VoiceModeUi,
    actions: VoiceModeActions,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.SpaceEvenly,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        CircleControl(
            icon = Icons.Filled.Settings,
            description = "Voice settings",
            container = MaterialTheme.colorScheme.surfaceContainerHighest,
            content = MaterialTheme.colorScheme.onSurfaceVariant,
            onClick = actions.onOpenSettings,
        )
        if (ui.mode == VoiceInputMode.HANDS_FREE) {
            CircleControl(
                icon = if (ui.muted) Icons.Filled.MicOff else Icons.Filled.Mic,
                description = if (ui.muted) "Unmute" else "Mute",
                container = MaterialTheme.colorScheme.surfaceContainerHighest,
                content = MaterialTheme.colorScheme.onSurfaceVariant,
                onClick = actions.onToggleMute,
            )
        } else {
            if (ui.tapToTalk) {
                val listening = ui.phase == VoicePhase.Listening
                val colors = MaterialTheme.colorScheme
                CircleControl(
                    icon = Icons.Filled.Mic,
                    description = "Tap to talk",
                    container = if (listening) colors.primary else colors.surfaceContainerHighest,
                    content = if (listening) colors.onPrimary else colors.onSurfaceVariant,
                    onClick = actions.onTapToTalk,
                )
            } else {
                HoldToTalkButton(active = ui.phase == VoicePhase.Listening, actions = actions)
            }
        }
        CircleControl(
            icon = Icons.Filled.Close,
            description = "Leave voice mode",
            container = MaterialTheme.colorScheme.primary,
            content = MaterialTheme.colorScheme.onPrimary,
            onClick = actions.onExit,
        )
    }
}

/** The push-to-talk button: hold to capture, release to send. */
@Composable
private fun HoldToTalkButton(
    active: Boolean,
    actions: VoiceModeActions,
) {
    Surface(
        shape = CircleShape,
        color = if (active) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.surfaceContainerHighest,
        modifier =
            Modifier
                .size(88.dp)
                .pointerInput(Unit) {
                    detectTapGestures(
                        onPress = {
                            actions.onHoldStart()
                            tryAwaitRelease()
                            actions.onHoldEnd()
                        },
                    )
                },
    ) {
        Box(contentAlignment = Alignment.Center) {
            Icon(
                Icons.Filled.Mic,
                contentDescription = "Hold to talk",
                tint = if (active) MaterialTheme.colorScheme.onPrimary else MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

@Composable
private fun CircleControl(
    icon: androidx.compose.ui.graphics.vector.ImageVector,
    description: String,
    container: androidx.compose.ui.graphics.Color,
    content: androidx.compose.ui.graphics.Color,
    onClick: () -> Unit,
) {
    Surface(
        onClick = onClick,
        shape = CircleShape,
        color = container,
        modifier = Modifier.size(64.dp),
    ) {
        Box(contentAlignment = Alignment.Center) {
            Icon(icon, contentDescription = description, tint = content)
        }
    }
}

internal fun caption(ui: VoiceModeUi): String =
    when {
        ui.mode == VoiceInputMode.HANDS_FREE && ui.muted -> "Muted"
        // The mic is closed until an opened chat loads; a hold pressed meanwhile reads this too.
        ui.loadingChat && ui.phase != VoicePhase.Speaking -> LOADING_CHAT
        ui.phase == VoicePhase.Idle -> if (ui.tapToTalk) "Tap to talk" else "Hold to talk"
        ui.phase == VoicePhase.Listening -> ui.partial.ifBlank { "Start talking" }
        ui.phase == VoicePhase.Thinking -> "Thinking…"
        else -> "Speaking…"
    }

/**
 * What the caption says out loud, which is not always what it shows.
 *
 * The visible copy leans on the orb and on trailing ellipses for tone; spoken, each phase has to
 * name itself, and a growing partial has to be marked as the words heard rather than an
 * instruction.
 */
internal fun spokenCaption(ui: VoiceModeUi): String =
    when {
        ui.mode == VoiceInputMode.HANDS_FREE && ui.muted -> "Microphone muted"
        ui.loadingChat && ui.phase != VoicePhase.Speaking -> LOADING_CHAT
        ui.phase == VoicePhase.Idle -> if (ui.tapToTalk) "Tap to talk" else "Hold to talk"
        ui.phase == VoicePhase.Listening -> SpokenText.transcript(ui.partial, error = null)
        ui.phase == VoicePhase.Thinking -> SpokenText.THINKING
        else -> "sotto is speaking"
    }

private const val VOICE_TAG = "SottoVoice"

/** The caption while a chat opened from the drawer loads (issue #444). */
private const val LOADING_CHAT = "Loading chat"

/** How long a push-to-talk follow-up waits for the owner to start answering. */
private const val FOLLOW_UP_SILENCE_MS = 8_000L

/** Short phrases played at random when previewing a voice in settings. */
private val VOICE_SAMPLES =
    listOf(
        "Hi, I'm sotto. This is how I sound.",
        "Hey there. Ready when you are.",
        "The quick brown fox jumps over the lazy dog.",
        "Your Mac is connected. What can I help with?",
        "It's a bright and clear afternoon.",
        "Testing, one, two, three. How does this sound?",
        "I can read your messages and speak the replies.",
        "sotto here, listening on-device and fully private.",
        "Sure thing. I'll take care of that for you.",
        "Good morning. Here's the first thing on your list.",
        "Pick whichever voice you like best.",
        "The weather looks pleasant today.",
        "Let's get to work.",
        "Nice to meet you. I'm all ears.",
        "Say the word and I'll get started.",
    )

private const val OVERLAY_ORB_SIZE = 96
private const val SCRIM_ALPHA = 0.32f
