// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.assist

import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.provider.Settings
import android.service.voice.VoiceInteractionService
import android.service.voice.VoiceInteractionSession
import android.service.voice.VoiceInteractionSessionService
import android.util.Log
import android.view.View
import androidx.compose.ui.platform.ComposeView
import androidx.lifecycle.setViewTreeLifecycleOwner
import androidx.lifecycle.setViewTreeViewModelStoreOwner
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.savedstate.setViewTreeSavedStateRegistryOwner
import com.doyledit.sotto.chat.ChatOrigin
import com.doyledit.sotto.chat.ConversationViewModel
import com.doyledit.sotto.settings.AppPreferencesStore
import com.doyledit.sotto.ui.conversation.PopupLaunchers
import com.doyledit.sotto.ui.conversation.VoiceOverlay
import com.doyledit.sotto.ui.theme.SottoTheme
import com.doyledit.sotto.voice.OnDeviceDictation
import com.doyledit.sotto.voice.OnDeviceTts
import com.doyledit.sotto.voice.VoiceEngines
import com.doyledit.sotto.voice.WakeWord

/**
 * The interaction service that makes sotto eligible to be the phone's assistant (issue #289,
 * part of the voice-invocation epic #282). Android requires an app claiming
 * [android.app.role.RoleManager.ROLE_ASSISTANT] to publish one of these, guarded by
 * `BIND_VOICE_INTERACTION` so only the system may bind it, with an XML descriptor naming the
 * session service and a recognition service.
 *
 * As the bound assistant this service also carries the standing that makes the hands-free wake
 * word reach a voice turn from the background (issue #388): [showSession] draws the assistant
 * session window over whatever app is on screen without `SYSTEM_ALERT_WINDOW`, and that path is
 * exempt from the background-activity-start rules a bare `startActivity` is silently refused by.
 * The wake-word service calls it through the singleton [instance] the system binds.
 */
class SottoVoiceInteractionService : VoiceInteractionService() {
    override fun onReady() {
        super.onReady()
        instance = this
        Log.i(TAG, "assistant bound")
    }

    override fun onShutdown() {
        if (instance === this) instance = null
        super.onShutdown()
    }

    companion object {
        // The system binds exactly one interaction service while sotto holds the assistant role,
        // so a bound instance means "sotto is the active assistant" and showSession is available.
        @Volatile
        private var instance: SottoVoiceInteractionService? = null

        /**
         * Ask the bound assistant to draw the voice overlay over the current app. Returns false
         * when sotto is not the active assistant (no service is bound), so the caller can fall
         * back to the in-app path. Safe to call from any process context: it forwards to the
         * assistant service instance, which is the one the background-activity-start rules exempt.
         */
        @Suppress("TooGenericExceptionCaught")
        fun showSession(): Boolean {
            val service = instance ?: return false
            return try {
                service.showSession(Bundle.EMPTY, 0)
                true
            } catch (error: Exception) {
                // The binding died between onReady and here, or the system no longer treats this as
                // the active service. Report failure so the caller takes the in-app fallback.
                Log.w(TAG, "showSession refused", error)
                false
            }
        }
    }
}

/** The system's entry point for creating an assist session. One session per invocation. */
class SottoVoiceInteractionSessionService : VoiceInteractionSessionService() {
    override fun onNewSession(args: Bundle?): VoiceInteractionSession = SottoVoiceInteractionSession(this)
}

/**
 * One assist invocation, drawn as a bottom-anchored voice overlay over whatever app is on screen
 * (issue #388), Siri / "Hey Google" style. The session hosts a `ComposeView` running the same
 * on-device voice loop the in-app voice mode uses ([VoiceOverlay]); [VoiceOverlaySessionHost]
 * supplies the view-tree owners a `ComposeView` needs outside an activity.
 *
 * Both a background "Hey sotto" (through [SottoVoiceInteractionService.showSession]) and an assist
 * gesture land here, so the two invocation paths share one overlay UI.
 *
 * The session owns its own [OnDeviceDictation] and [OnDeviceTts] because it is a separate window
 * from the activity and cannot share the activity's engines. [OnDeviceTts] holds a ~330 MB Kokoro
 * model, so leaving the overlay [finish]es the session, which releases both engines in
 * [onDestroy] rather than leaving them loaded while the overlay is dismissed. The microphone is
 * exclusive, so the session pauses the always-on wake-word listener while it captures and resumes
 * it on teardown.
 *
 * Arguments:
 *     service: The session service the system created this session from; its context is used.
 */
class SottoVoiceInteractionSession(
    service: SottoVoiceInteractionSessionService,
) : VoiceInteractionSession(service) {
    private val host = VoiceOverlaySessionHost()
    private val wakeWord by lazy { WakeWord.getInstance(context) }
    private var dictation: OnDeviceDictation? = null
    private var tts: OnDeviceTts? = null
    private var micReleased = false
    private var finishing = false

    override fun onCreateContentView(): View {
        val appContext = context.applicationContext
        val theme = AppPreferencesStore.forContext(appContext).state.value.theme
        // The recognizer is the process-wide warm engine (pre-warmed by the hotword service), so a
        // wake meets an already-loaded STT model instead of a multi-second cold load. TTS stays
        // session-owned: it is only needed once a reply is in flight and costs ~330 MB to hold.
        val dictationEngine = VoiceEngines.dictation(appContext).also { dictation = it }
        val ttsEngine = OnDeviceTts(appContext).also { tts = it }
        return ComposeView(context).apply {
            setViewTreeLifecycleOwner(host)
            setViewTreeViewModelStoreOwner(host)
            setViewTreeSavedStateRegistryOwner(host)
            Log.i(TAG, "voice overlay content created")
            setContent {
                SottoTheme(theme = theme) {
                    VoiceOverlay(
                        // Resolves against the host's ViewModelStore, so the overlay's engine is
                        // scoped to this one invocation and cleared with it. The factory is the
                        // production transport wiring, the same one the activity uses, marked as
                        // the wake origin: every turn of this session sends X-Sotto-Origin: wake,
                        // so the chat it starts waits under Voice commands until it is kept.
                        viewModel =
                            viewModel(
                                factory = ConversationViewModel.transportFactory(appContext, origin = ChatOrigin.WAKE),
                            ),
                        dictation = dictationEngine,
                        tts = ttsEngine,
                        onExit = { dismiss() },
                        launchers =
                            PopupLaunchers(
                                contactsPrompt = {
                                    startPopupActivity(Intent(context, ContactsPermissionActivity::class.java))
                                },
                                callPrompt = {
                                    startPopupActivity(Intent(context, CallPermissionActivity::class.java))
                                },
                                appSettings = {
                                    startPopupActivity(
                                        Intent(
                                            Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                                            Uri.fromParts("package", context.packageName, null),
                                        ),
                                    )
                                },
                            ),
                    )
                }
            }
        }
    }

    override fun onShow(
        args: Bundle?,
        showFlags: Int,
    ) {
        super.onShow(args, showFlags)
        Log.i(TAG, "voice overlay shown")
        // Take the microphone from the always-on listener before the overlay starts capturing. The
        // mic is exclusive, so we resume the overlay's own view tree (which starts capture) only
        // once the listener's recorder is actually closed; acquireForOverlay awaits that and marks
        // overlayActive at once so the in-app handoff stands down. Racing the two recorders opened
        // the overlay onto a still-held mic.
        micReleased = false
        wakeWord.acquireForOverlay { host.toResumed() }
    }

    override fun onHide() {
        super.onHide()
        Log.i(TAG, "voice overlay hidden")
        // The window is going away: our Close/tap-away, or the system hiding the session (Home,
        // another assist). The platform keeps a session warm and hides rather than destroys it, so
        // releasing the microphone only in onDestroy would leave the always-on listener paused
        // (the wake word dead) after the first use. Release it here, then finish() so the ~330 MB
        // engines are freed in onDestroy instead of lingering behind a hidden window.
        releaseMic()
        // Stop being a shown surface now, so the dictation engine's ownership returns to whatever
        // was under the overlay even if the platform keeps this session warm without destroying it.
        host.toHidden()
        dismiss()
    }

    override fun onDestroy() {
        // Belt and braces: release the mic in case onDestroy ever arrives without onHide.
        releaseMic()
        // Tear the composition down (its onDispose stops the mic and any speech), then release the
        // session-owned TTS. The recognizer is the shared warm engine, so it is not closed here.
        host.toDestroyed()
        tts?.close()
        dictation = null
        tts = null
        super.onDestroy()
    }

    /**
     * Hand the microphone back to the always-on listener. [OnDeviceDictation.cancel] only signals
     * the capture loop to stop; the recorder closes a moment later, so we resume the listener only
     * after [OnDeviceDictation.awaitReleased] confirms the overlay's recorder is gone. Resuming
     * immediately reopened the wake mic while the overlay recorder was still closing, which threw
     * "microphone unavailable" and killed the wake loop. The resume runs on the process-scoped
     * handoff (not this session, which is being destroyed), so it always completes. The dictation
     * reference is captured now because [onDestroy] nulls the field.
     */
    private fun releaseMic() {
        if (micReleased) return
        micReleased = true
        val engine = dictation
        engine?.cancel()
        tts?.stop()
        wakeWord.releaseForOverlay { engine?.awaitReleased() }
    }

    /**
     * Start an activity from the session window. A bare `startActivity` is refused from here (the
     * session is not an activity), and the assistant's own launcher is the sanctioned path.
     */
    @Suppress("TooGenericExceptionCaught")
    private fun startPopupActivity(intent: Intent) {
        try {
            startAssistantActivity(intent)
        } catch (error: Exception) {
            Log.w(TAG, "could not start an activity from the popup", error)
        }
    }

    /** Finish the session once; finish() reaches here again through onHide, hence the guard. */
    private fun dismiss() {
        if (finishing) return
        finishing = true
        finish()
    }
}

private const val TAG = "SottoAssistant"
