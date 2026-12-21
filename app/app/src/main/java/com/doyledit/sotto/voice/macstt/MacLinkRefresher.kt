// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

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

    /** Begin refreshing. A second call while running does nothing. */
    @Synchronized
    fun start() {
        if (job?.isActive == true) return
        job =
            scope.launch {
                while (isActive) {
                    if (policy.enabled()) runCatching { link.refresh() }
                    delay(MacLinkStatus.REFRESH_MS)
                }
            }
    }

    /** Stop refreshing; the cached answer simply ages out after 60 s. */
    @Synchronized
    fun stop() {
        job?.cancel()
        job = null
    }
}
