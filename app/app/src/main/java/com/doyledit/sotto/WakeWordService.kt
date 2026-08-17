// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.util.Log
import com.doyledit.sotto.assist.SottoVoiceInteractionService
import com.doyledit.sotto.voice.VoiceEngines
import com.doyledit.sotto.voice.WakeWord
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

/**
 * The always-listening hotword foreground service (issue #288, part of the voice-invocation
 * epic #282). It runs the process-scoped [com.doyledit.sotto.voice.WakeWordListener] in a
 * service-owned scope so "Hey Sotto" opens a voice turn hands-free, alongside (not instead of)
 * the existing push-to-talk and the voice-mode button.
 *
 * It runs only when the user turned the wake word on and the microphone permission is granted
 * (see [start]), and it declares the `microphone` foreground-service type, so the system shows
 * the microphone indicator the entire time it listens. That visibility is the point: an
 * always-open microphone is opt-in and never silent about being open. Audio never leaves the
 * spotter, which holds only its own short rolling window; nothing is recorded or sent.
 *
 * On a detection the service signals the [com.doyledit.sotto.voice.WakeWordEvents] latch and
 * brings [MainActivity] to the front, which enters voice mode. Starting an activity from the
 * background is restricted on Android 10+, so that leg lands when the app holds the assistant
 * role (issue #289, which the user grants from settings) or is already visible; the latch covers
 * the rest, so a wake fired without the role is honored the moment the app is next on screen,
 * and the ongoing notification is tappable as the manual route.
 *
 * Lifecycle: the listener runs in [scope]; [onDestroy] cancels it, which releases the
 * microphone and the model. If the listener reports an error (no model, or capture denied) the
 * service stops itself rather than holding a microphone notification that can hear nothing.
 */
class WakeWordService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        if (!startForegroundNotified()) {
            stopSelf()
            return
        }
        // Warm the shared recognizer while we listen for the wake, so a spotted "Hey Sotto" meets
        // an already-loaded STT model instead of a multi-second cold load before it can hear the
        // user (issue #388 follow-up). The mic is opened only per turn, so this holds no recorder.
        VoiceEngines.prewarm(this)
        val wakeWord = WakeWord.getInstance(this)
        scope.launch {
            wakeWord.listener.detections.collect {
                openVoiceMode(wakeWord)
            }
        }
        // run() returns only when the loop gives up (no model, or capture denied). Holding a
        // microphone notification past that would claim to be listening when nothing is.
        scope.launch {
            wakeWord.listener.run()
            Log.w(TAG, "wake word stopped: ${wakeWord.listener.state.value.error}")
            stopSelf()
        }
    }

    // START_NOT_STICKY, unlike the tool link's START_STICKY: a microphone foreground service is
    // while-in-use, so a system-initiated restart with no visible activity would be refused at
    // startForeground and take the process with it. MainActivity restarts it from the foreground.
    override fun onStartCommand(
        intent: Intent?,
        flags: Int,
        startId: Int,
    ): Int = START_NOT_STICKY

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    /**
     * Turn a spotted wake into a voice turn. The primary path is the assistant session overlay
     * ([SottoVoiceInteractionService.showSession]): as the bound assistant Sotto may draw that
     * window over the current app from the background, which the background-activity-start rules
     * exempt (issue #388), so a wake reaches a voice turn wherever the phone is.
     *
     * The fallback (Sotto is not the active assistant, so no session is bound) is the older path:
     * latch the wake and try to bring the app forward. A bare background `startActivity` is
     * silently refused on Android 10+, so that leg lands only when the app is already visible, and
     * the latch lets the wake be honored the moment a screen next composes. On the overlay path the
     * latch is deliberately not signalled, so the in-app [WakeWordHandoff] does not also open voice
     * mode over the same phrase.
     *
     * Arguments:
     *     wakeWord: The process hotword graph, whose latch backs the fallback path.
     */
    private fun openVoiceMode(wakeWord: WakeWord) {
        if (SottoVoiceInteractionService.showSession()) return
        wakeWord.events.signal()
        startActivity(voiceModeIntent(this))
    }

    /**
     * Post the ongoing notification and enter the foreground as a microphone service. Returns
     * false if the platform refuses (a microphone foreground service may only start while the
     * app has while-in-use access), so the caller can stop instead of crashing the process.
     */
    @Suppress("TooGenericExceptionCaught")
    private fun startForegroundNotified(): Boolean =
        try {
            startForegroundListening()
            true
        } catch (error: Exception) {
            Log.w(TAG, "microphone foreground service refused", error)
            false
        }

    private fun startForegroundListening() {
        val manager = getSystemService(NotificationManager::class.java)
        // We are (re-)arming and about to show the ongoing listening notification, so clear any
        // stale "tap to resume" prompt left by the boot/update re-arm. Otherwise, resuming through
        // any other foreground path (opening the app from the launcher) leaves that prompt sitting
        // in the shade next to the live "Listening" notification, contradicting it.
        manager.cancel(RESUME_NOTIFICATION_ID)
        manager.createNotificationChannel(
            NotificationChannel(
                CHANNEL_ID,
                getString(R.string.wake_word_channel_name),
                NotificationManager.IMPORTANCE_LOW,
            ),
        )
        val notification: Notification =
            Notification.Builder(this, CHANNEL_ID)
                .setContentTitle(getString(R.string.app_name))
                .setContentText(getString(R.string.wake_word_notification_text))
                .setSmallIcon(R.mipmap.ic_launcher)
                .setContentIntent(
                    PendingIntent.getActivity(
                        this,
                        0,
                        voiceModeIntent(this),
                        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
                    ),
                )
                .setOngoing(true)
                .build()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }
    }

    companion object {
        private const val TAG = "SottoWakeWord"
        private const val CHANNEL_ID = "sotto_wake_word"
        private const val NOTIFICATION_ID = 1002

        // The dismissible "tap to resume" prompt after a reboot/update (see [postReArmPrompt]).
        // Distinct from the ongoing listening notification (1002) so the two never overwrite one
        // another, and clear of the alert slots (2002+) so nothing collides.
        private const val RESUME_NOTIFICATION_ID = 1003

        private fun voiceModeIntent(context: Context): Intent =
            Intent(context, MainActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)

        /**
         * Start the hotword service, but only when the wake word is on and the microphone
         * permission is granted (see [WakeWord.isArmed]). Called from a foreground context (the
         * activity on launch, or the voice-settings toggle) so the microphone
         * foreground-service start is allowed under the while-in-use restrictions. Idempotent
         * when already running.
         *
         * Arguments:
         *     context: The context to start the service from.
         */
        fun start(context: Context) {
            if (!WakeWord.isArmed(context)) return
            try {
                context.startForegroundService(Intent(context, WakeWordService::class.java))
            } catch (refused: IllegalStateException) {
                // ForegroundServiceStartNotAllowedException (an IllegalStateException) when a
                // background caller (the boot / app-update re-arm) is not allowed to start a
                // microphone foreground service. Not fatal: the next foreground launch re-arms.
                Log.w(TAG, "wake word foreground start refused from the background", refused)
            }
        }

        /**
         * Stop the hotword service and release the microphone. Called when the user turns the
         * wake word off.
         *
         * Arguments:
         *     context: The context to stop the service from.
         */
        fun stop(context: Context) {
            context.stopService(Intent(context, WakeWordService::class.java))
        }

        /**
         * Post a dismissible "tap to resume" notification after a reboot or app update. On
         * Android 14+ a `microphone` foreground service started from the background is denied the
         * microphone (the start is allowed, then the mic is stripped and the service crash-loops),
         * and the assistant role does not exempt it, so [WakeWordReArmReceiver] cannot silently
         * restart the loop there. This gives the user a one-tap path instead: tapping opens
         * [MainActivity], which re-arms the wake word from the foreground.
         *
         * A no-op when the wake word is off or the microphone is not granted ([WakeWord.isArmed]),
         * since there is nothing to resume, and the post is silently dropped without
         * `POST_NOTIFICATIONS`. It rides the wake-word channel (quiet, no heads-up): a reboot must
         * not ding the phone, it just waits in the shade. Idempotent under one notification id.
         *
         * Arguments:
         *     context: The context to post from (an application context is fine).
         */
        fun postReArmPrompt(context: Context) {
            if (!WakeWord.isArmed(context)) return
            val manager = context.getSystemService(NotificationManager::class.java)
            if (!manager.areNotificationsEnabled()) return
            manager.createNotificationChannel(
                NotificationChannel(
                    CHANNEL_ID,
                    context.getString(R.string.wake_word_channel_name),
                    NotificationManager.IMPORTANCE_LOW,
                ),
            )
            val notification: Notification =
                Notification.Builder(context, CHANNEL_ID)
                    .setContentTitle(context.getString(R.string.wake_resume_notification_title))
                    .setContentText(context.getString(R.string.wake_resume_notification_text))
                    .setSmallIcon(R.mipmap.ic_launcher)
                    .setContentIntent(
                        PendingIntent.getActivity(
                            context,
                            0,
                            voiceModeIntent(context),
                            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
                        ),
                    )
                    .setAutoCancel(true)
                    .build()
            manager.notify(RESUME_NOTIFICATION_ID, notification)
        }
    }
}
