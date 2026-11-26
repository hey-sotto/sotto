// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.util.Log
import com.doyledit.sotto.notify.Alerts
import com.doyledit.sotto.sync.SyncGraph
import com.doyledit.sotto.tools.ToolLoop
import com.doyledit.sotto.transport.MacPeerStore
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

/**
 * The foreground service that keeps the phone's two standing links to the Mac attached: the
 * tool-control stream (docs/specs/tools.md sections 3 and 4.3) and the `sotto/sync/1` session
 * that reconciles chats, projects, messages, and tool toggles (docs/specs/sync.md section
 * 10). Both run in a service-owned scope, so the phone answers `tool.invoke` frames and keeps
 * its mirror current while the app is backgrounded (the assistant is a background actor). The
 * ongoing notification is the user's visible, dismissible signal that the link is live.
 *
 * It runs only when a Mac is paired (see [start]): a fresh, unpaired install has nothing to
 * connect to, so it shows no persistent notification and spins no reconnect loop. The link is
 * brought up from the pairing screen on success and on every subsequent launch from
 * [MainActivity].
 *
 * Lifecycle: both loops run in [scope]; [onDestroy] cancels it, which closes the current
 * control and sync streams and stops both reconnect loops, so stopping the service leaks no
 * coroutine or socket. A voice barge-in cancels a turn through the handler, not the service, so the link
 * stays up across turns. The service declares the `specialUse` type because Android 15
 * time-limits `dataSync` to about six hours per 24; if the platform still calls [onTimeout],
 * [ToolLinkTimeout] stops the loops and raises a standing "link paused" notice.
 */
class ToolLoopService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val loops = mutableListOf<Job>()
    private lateinit var timeout: ToolLinkTimeout

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        startForegroundNotified()
        val controller = ToolLoop.getInstance(this).controller
        loops += scope.launch { controller.run() }
        // The sync session rides the same lifetime as the tool link: both are the phone's
        // standing connections to the Mac, and both must die with the service (sync.md 10).
        val sync = SyncGraph.getInstance(this).engine
        loops += scope.launch { sync.run() }
        val alerts = Alerts.getInstance(this)
        timeout = ToolLinkTimeout(loops, alerts, ::stopSelf)
        // The service is running again, so a "link paused" notice from the last timeout is stale.
        resolveLinkPaused(alerts)
    }

    override fun onStartCommand(
        intent: Intent?,
        flags: Int,
        startId: Int,
    ): Int = START_STICKY

    // If the platform ends the foreground-service time limit it calls onTimeout, and the service
    // MUST stop promptly or the app is killed for the policy violation. Both the API 34 and API 35
    // signatures are overridden so the right one is honored per platform.
    override fun onTimeout(startId: Int) = stopOnTimeout()

    override fun onTimeout(
        startId: Int,
        fgsType: Int,
    ) = stopOnTimeout()

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    private fun stopOnTimeout() {
        Log.i(TAG, "foreground-service timeout reached; stopping the tool link")
        timeout.onTimeout()
    }

    private fun startForegroundNotified() {
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(
            NotificationChannel(
                CHANNEL_ID,
                getString(R.string.tool_loop_channel_name),
                NotificationManager.IMPORTANCE_LOW,
            ),
        )
        val notification: Notification =
            Notification.Builder(this, CHANNEL_ID)
                .setContentTitle(getString(R.string.app_name))
                .setContentText(getString(R.string.tool_loop_notification_text))
                .setSmallIcon(R.mipmap.ic_launcher)
                .setOngoing(true)
                .build()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }
    }

    companion object {
        private const val TAG = "ToolLoopService"
        private const val CHANNEL_ID = "sotto_tool_loop"
        private const val NOTIFICATION_ID = 1001

        /**
         * Start the tool-loop foreground service, but only when a Mac is actually paired.
         * Called from a foreground context (the activity, or the pairing screen on success) so
         * the start is allowed under the background-start restrictions. A no-op when the phone
         * has not paired (there is nothing to connect to), and idempotent when already running.
         *
         * Arguments:
         *     context: The context to start the service from.
         */
        fun start(context: Context) {
            if (MacPeerStore.forContext(context).load() == null) return
            context.startForegroundService(Intent(context, ToolLoopService::class.java))
        }
    }
}
