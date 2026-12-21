// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

/**
 * Keeps [MacLinkStatus] fresh in the background while the app is on screen: a probe at once and
 * then every [MacLinkStatus.REFRESH_MS]. It never runs inside a capture's start path, and it
 * sends nothing at all while the [MacTranscriptionPolicy] is off.
 *
 * Arguments:
 *     link: The cache to refresh.
 *     policy: Probing is skipped while this says off.
 *     scope: Runs the loop on a background dispatcher.
 */
class MacLinkRefresher(
    private val link: MacLinkStatus,
    private val policy: MacTranscriptionPolicy,
    private val scope: CoroutineScope,
) {
    private var job: Job? = null
    private val wake = Channel<Unit>(Channel.CONFLATED)

    /** Begin refreshing. A second call while running does nothing. */
    @Synchronized
    fun start() {
        if (job?.isActive == true) return
        job =
            scope.launch {
                while (isActive) {
                    if (policy.enabled()) runCatching { link.refresh() }
                    // A poke ends the wait early, so a toggle turned on probes now, not up to 30 s later.
                    withTimeoutOrNull(MacLinkStatus.REFRESH_MS) { wake.receive() }
                }
            }
    }

    /** Probe now instead of at the next tick (the policy is still checked first). */
    fun poke() {
        wake.trySend(Unit)
    }

    /** Stop refreshing; the cached answer simply ages out after 60 s. */
    @Synchronized
    fun stop() {
        job?.cancel()
        job = null
    }
}
