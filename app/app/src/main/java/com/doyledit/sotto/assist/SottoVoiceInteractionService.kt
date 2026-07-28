// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.assist

import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.service.voice.VoiceInteractionService
import android.service.voice.VoiceInteractionSession
import android.service.voice.VoiceInteractionSessionService
import android.util.Log
import androidx.annotation.RequiresApi
import com.doyledit.sotto.MainActivity

/**
 * The interaction service that makes Sotto eligible to be the phone's assistant (issue #289,
 * part of the voice-invocation epic #282). Android requires an app claiming
 * [android.app.role.RoleManager.ROLE_ASSISTANT] to publish one of these, guarded by
 * `BIND_VOICE_INTERACTION` so only the system may bind it, with an XML descriptor naming the
 * session service and a recognition service.
 *
 * The service itself holds no state and starts nothing: it exists so the platform has an
 * assistant to bind, and so the assist gesture has somewhere to go. The work happens in the
 * session ([SottoVoiceInteractionSession]), which hands the invocation to the app's own UI.
 */
class SottoVoiceInteractionService : VoiceInteractionService() {
    override fun onReady() {
        super.onReady()
        Log.i(TAG, "assistant bound")
    }
}

/** The system's entry point for creating an assist session. One session per invocation. */
class SottoVoiceInteractionSessionService : VoiceInteractionSessionService() {
    override fun onNewSession(args: Bundle?): VoiceInteractionSession = SottoVoiceInteractionSession(this)
}

/**
 * One assist invocation. Sotto draws no assistant overlay of its own: the conversation screen
 * already is the voice UI (the design's full-screen voice mode), so the session's whole job is
 * to bring [MainActivity] up carrying the assist action and get out of the way. The activity is
 * the single place that turns an assist into an [AssistInvocations] entry, so the gesture
 * behaves identically however it arrived (through this session or straight to the activity).
 *
 * Coming through the session rather than only an activity intent-filter is what makes the
 * gesture work from anywhere, including over the lock screen and over another app, and it is
 * the same standing that lets the wake-word service start an activity from the background.
 *
 * Arguments:
 *     service: The session service the system created this session from; its context is used.
 */
class SottoVoiceInteractionSession(
    service: SottoVoiceInteractionSessionService,
) : VoiceInteractionSession(service) {
    // The framework shows the session's own window right after onShow unless the session opts
    // out here, and hiding from inside onShow cannot beat it (hiding is an async call to the
    // system server). Since the session draws nothing, opting out is what keeps an empty
    // assistant window from flashing over the activity it just launched. Only Android 10+ asks;
    // below it the hide() in onShow is the whole story.
    @RequiresApi(Build.VERSION_CODES.Q)
    override fun onPrepareShow(
        args: Bundle?,
        showFlags: Int,
    ) {
        super.onPrepareShow(args, showFlags)
        setUiEnabled(false)
    }

    override fun onShow(
        args: Bundle?,
        showFlags: Int,
    ) {
        super.onShow(args, showFlags)
        val keyboard = args?.getBoolean(Intent.EXTRA_ASSIST_INPUT_HINT_KEYBOARD) == true
        startAssistantActivity(
            Intent(context, MainActivity::class.java)
                .setAction(AssistIntents.ACTION_ASSIST)
                .putExtra(Intent.EXTRA_ASSIST_INPUT_HINT_KEYBOARD, keyboard)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP),
        )
        // The session draws nothing, so dismiss it rather than leaving an empty overlay sitting
        // above the activity it just launched.
        hide()
    }
}

private const val TAG = "SottoAssistant"
