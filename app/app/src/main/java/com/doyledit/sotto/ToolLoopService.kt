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
import com.doyledit.sotto.tools.ToolLoop
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

/**
 * The foreground service that keeps the tool-control stream to the Mac attached (docs/specs/
 * tools.md sections 3 and 4.3). It runs the process-scoped [ToolLoop] controller in a
 * service-owned scope, so the phone answers `tool.invoke` frames while the app is backgrounded
 * (the assistant is a background actor). The ongoing notification is the user's visible,
 * dismissible signal that the link is live.
 *
 * Lifecycle: the controller runs in [scope]; [onDestroy] cancels it, which closes the current
 * control stream and stops the reconnect loop, so stopping the service leaks no coroutine or
 * socket. A voice barge-in cancels a turn through the handler, not the service, so the link
 * stays up across turns.
 */
class ToolLoopService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        startForegroundNotified()
        val controller = ToolLoop.getInstance(this).controller
        scope.launch { controller.run() }
    }

    override fun onStartCommand(
        intent: Intent?,
        flags: Int,
        startId: Int,
    ): Int = START_STICKY

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    private fun startForegroundNotified() {
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, CHANNEL_NAME, NotificationManager.IMPORTANCE_LOW),
        )
        val notification: Notification =
            Notification.Builder(this, CHANNEL_ID)
                .setContentTitle(getString(R.string.app_name))
                .setContentText(getString(R.string.tool_loop_notification_text))
                .setSmallIcon(R.mipmap.ic_launcher)
                .setOngoing(true)
                .build()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }
    }

    companion object {
        private const val CHANNEL_ID = "sotto_tool_loop"
        private const val CHANNEL_NAME = "Assistant link"
        private const val NOTIFICATION_ID = 1001

        /**
         * Start the tool-loop foreground service. Called from a foreground context (the
         * activity) so the start is allowed under the background-start restrictions.
         *
         * Arguments:
         *     context: The context to start the service from.
         */
        fun start(context: Context) {
            context.startForegroundService(Intent(context, ToolLoopService::class.java))
        }
    }
}
