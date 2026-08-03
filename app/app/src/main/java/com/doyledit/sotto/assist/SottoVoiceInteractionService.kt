// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.assist

import android.os.Bundle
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
import com.doyledit.sotto.chat.ConversationViewModel
import com.doyledit.sotto.settings.AppPreferencesStore
import com.doyledit.sotto.ui.conversation.VoiceOverlay
import com.doyledit.sotto.ui.theme.SottoTheme
import com.doyledit.sotto.voice.OnDeviceDictation
import com.doyledit.sotto.voice.OnDeviceTts
import com.doyledit.sotto.voice.WakeWord

/**
 * The interaction service that makes Sotto eligible to be the phone's assistant (issue #289,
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
        // The system binds exactly one interaction service while Sotto holds the assistant role,
        // so a bound instance means "Sotto is the active assistant" and showSession is available.
        @Volatile
        private var instance: SottoVoiceInteractionService? = null

        /**
         * Ask the bound assistant to draw the voice overlay over the current app. Returns false
         * when Sotto is not the active assistant (no service is bound), so the caller can fall
         * back to the in-app path. Safe to call from any process context: it forwards to the
         * assistant service instance, which is the one the background-activity-start rules exempt.
         */
        fun showSession(): Boolean {
            val service = instance ?: return false
            service.showSession(Bundle.EMPTY, 0)
            return true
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
 * Both a background "Hey Sotto" (through [SottoVoiceInteractionService.showSession]) and an assist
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

    override fun onCreateContentView(): View {
        val appContext = context.applicationContext
        val theme = AppPreferencesStore.forContext(appContext).state.value.theme
        val dictationEngine = OnDeviceDictation(appContext).also { dictation = it }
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
                        // production transport wiring, the same one the activity uses.
                        viewModel = viewModel(factory = ConversationViewModel.transportFactory(appContext)),
                        dictation = dictationEngine,
                        tts = ttsEngine,
                        onExit = { finish() },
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
        // Take the microphone from the always-on listener before the overlay starts capturing,
        // and tell the in-app handoff (if the app is also foreground) to stand down. The mic is
        // exclusive, so the listener must release its recorder; the handoff must not resume it.
        wakeWord.setOverlayActive(true)
        wakeWord.listener.pause()
        host.toResumed()
    }

    override fun onDestroy() {
        // Tear the composition down first: its onDispose stops the mic and any speech, so the
        // engines are idle before they are released here.
        host.toDestroyed()
        dictation?.close()
        tts?.close()
        dictation = null
        tts = null
        // Hand the microphone back to the always-on listener and let the in-app handoff resume it.
        wakeWord.listener.resume()
        wakeWord.setOverlayActive(false)
        super.onDestroy()
    }
}

private const val TAG = "SottoAssistant"
