// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.notify

import android.app.Activity
import android.app.Application
import android.content.Context
import android.os.Bundle

/**
 * The process-scoped alert graph (issue #301). One [AlertCenter] over one [AndroidNotifier] is
 * shared by every source that can raise an alert (the conversation ViewModel, the tool loop, the
 * confirmation bridge), because the de-duplication and foreground rules only work if they all
 * see the same showing set.
 *
 * A singleton for the same reason [com.doyledit.sotto.tools.ToolLoop] is: the sources live in
 * different scopes (a ViewModel, a foreground service, a plain object), and none of them can own
 * the others. The Android pieces it holds only run on a device, so this class carries no unit
 * tests; the tested seams are [AlertCenter] and [LinkLossWatcher].
 */
object Alerts {
    @Volatile
    private var center: AlertCenter? = null

    /** The process-wide alert center, built on first use. */
    fun getInstance(context: Context): AlertCenter {
        val existing = center
        if (existing != null) return existing
        return synchronized(this) {
            center ?: AlertCenter(AndroidNotifier(context)).also { center = it }
        }
    }

    /**
     * Wire the app's foreground state into the center, so alerts are suppressed while the user
     * is looking at the app and the tray is cleared when they open it. Called once from
     * [com.doyledit.sotto.SottoApplication].
     *
     * Arguments:
     *     application: The application to observe.
     */
    fun install(application: Application) {
        application.registerActivityLifecycleCallbacks(VisibilityWatcher(getInstance(application)))
    }
}

/**
 * Tracks whether any activity is started, which is the app's own definition of "the user can see
 * this". Counting starts rather than watching a single activity keeps a configuration change (the
 * old activity stops after the new one starts) from reading as a trip to the background.
 *
 * Arguments:
 *     center: The center told about each change.
 */
private class VisibilityWatcher(private val center: AlertCenter) : Application.ActivityLifecycleCallbacks {
    private var started = 0

    override fun onActivityStarted(activity: Activity) {
        started++
        if (started == 1) center.onVisibilityChanged(foreground = true)
    }

    override fun onActivityStopped(activity: Activity) {
        started--
        if (started == 0) center.onVisibilityChanged(foreground = false)
    }

    override fun onActivityCreated(
        activity: Activity,
        savedInstanceState: Bundle?,
    ) = Unit

    override fun onActivityResumed(activity: Activity) = Unit

    override fun onActivityPaused(activity: Activity) = Unit

    override fun onActivitySaveInstanceState(
        activity: Activity,
        outState: Bundle,
    ) = Unit

    override fun onActivityDestroyed(activity: Activity) = Unit
}
