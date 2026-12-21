// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto

import android.app.Activity
import android.app.Application
import android.os.Bundle
import com.doyledit.sotto.diagnostics.LinkEventCollapser
import com.doyledit.sotto.diagnostics.ProcessDiagnosticsLog
import com.doyledit.sotto.notify.Alerts
import com.doyledit.sotto.transport.SidecarHost
import com.doyledit.sotto.voice.macstt.MacStt

/**
 * The application entry point. Starts the in-process dial sidecar on launch so the
 * iroh transport to the Mac is up before the first turn (transport spec 2.6), and
 * installs the alert center so a turn failure, a waiting device action, or a lost
 * link reaches the user while the app is not on screen (issue #301).
 */
class SottoApplication : Application() {
    override fun onCreate() {
        super.onCreate()
        SidecarHost.start(this)
        Alerts.install(this)
        registerActivityLifecycleCallbacks(FlushDiagnosticsOnStop())
        MacStt.installRefreshOnForeground(this)
    }

    // Writes the diagnostics log's batched events when the app leaves the screen, so a short
    // session is not lost to a process kill. Never builds the log (that would read a preference file on the
    // main thread): if nothing built it yet, nothing is pending.
    private class FlushDiagnosticsOnStop : ActivityLifecycleCallbacks {
        override fun onActivityStopped(activity: Activity) {
            // Pending failure streaks first, so an outage in progress survives a force stop.
            LinkEventCollapser.flushAll()
            ProcessDiagnosticsLog.peek()?.flushAsync()
        }

        override fun onActivityCreated(
            activity: Activity,
            savedInstanceState: Bundle?,
        ) = Unit

        override fun onActivityStarted(activity: Activity) = Unit

        override fun onActivityResumed(activity: Activity) = Unit

        override fun onActivityPaused(activity: Activity) = Unit

        override fun onActivitySaveInstanceState(
            activity: Activity,
            outState: Bundle,
        ) = Unit

        override fun onActivityDestroyed(activity: Activity) = Unit
    }
}
