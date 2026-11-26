// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto

import com.doyledit.sotto.notify.AlertSink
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

    /** Handle a timeout. A second call for the same service instance does nothing. */
    fun onTimeout() {
        if (!handled.compareAndSet(false, true)) return
        loops.forEach { it.cancel() }
        alerts.raise(SottoAlert.LinkPaused)
        stopService()
    }
}
