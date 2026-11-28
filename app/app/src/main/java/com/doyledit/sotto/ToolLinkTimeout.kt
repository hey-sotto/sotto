// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto

import com.doyledit.sotto.notify.AlertSink
import com.doyledit.sotto.notify.AlertSlot
import com.doyledit.sotto.notify.SottoAlert
import kotlinx.coroutines.Job
import java.util.concurrent.atomic.AtomicBoolean

/**
 * What [ToolLoopService] does when the platform ends its foreground-service time limit
 * (`onTimeout`): stop both standing loops, say so once, and stop the service. The platform
 * requires the service to stop promptly, and nothing restarts it until Sotto is opened, so the
 * phone must not go quiet silently. The notice is a standing alert resolved by
 * [com.doyledit.sotto.notify.LinkLossWatcher] when the control stream opens again.
 *
 * Arguments:
 *     loops: The control-stream and sync jobs to cancel.
 *     alerts: Where the one-line notice goes.
 *     stopService: Stops the service itself.
 */
class ToolLinkTimeout(
    private val loops: List<Job>,
    private val alerts: AlertSink,
    private val stopService: () -> Unit,
) {
    private val handled = AtomicBoolean(false)

    /**
     * Handle a timeout. The service holds one instance, so the platform delivering both
     * `onTimeout` signatures for one timeout posts once; a restarted service builds a new
     * instance and can post again after a real second timeout.
     */
    fun onTimeout() {
        if (!handled.compareAndSet(false, true)) return
        loops.forEach { it.cancel() }
        alerts.raise(SottoAlert.LinkPaused)
        stopService()
    }
}

/**
 * Clear the "link paused" notice because the service is running again: "paused" is no longer
 * true, so the owner who just reopened Sotto must not see it next to a retrying link. The
 * control stream opening ([com.doyledit.sotto.notify.LinkLossWatcher]) is the backstop.
 *
 * Arguments:
 *     alerts: Where the notice was raised.
 */
fun resolveLinkPaused(alerts: AlertSink) = alerts.resolve(AlertSlot.LINK_PAUSED)
