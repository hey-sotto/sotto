// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.getAndUpdate

/**
 * The latch between the hotword service and the UI (issue #288). The service can spot the
 * wake phrase while no screen is composed, so a wake waits here rather than being broadcast
 * into a void: whichever composition comes up next (the activity the service brought to the
 * front, or the one the user opens) [consume]s it and enters voice mode.
 *
 * Two rules keep that from surprising the user:
 *
 * - [consume] hands the wake to exactly one caller, so a recomposition cannot open voice mode
 *   twice off a single "Hey Sotto".
 * - A wake goes stale after [freshnessMillis]. Without the assistant role the service often
 *   cannot foreground the app at all, and a wake honored an hour later would drop the user
 *   into a live microphone they did not ask for just then. A stale wake is dropped, not held.
 *
 * Arguments:
 *     freshnessMillis: How long a pending wake may wait before it is dropped instead.
 *     clock: Wall-clock milliseconds, injected for tests.
 */
class WakeWordEvents(
    private val freshnessMillis: Long = DEFAULT_WAKE_FRESHNESS_MILLIS,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    private val _pending = MutableStateFlow<Long?>(null)

    /** When the waiting wake fired, or null when none is waiting. */
    val pending: StateFlow<Long?> = _pending.asStateFlow()

    /** Record that the wake phrase fired. */
    fun signal() {
        _pending.value = clock()
    }

    /**
     * Claim a pending wake. Returns true only for the caller that got it, and only while the
     * wake is still fresh; either way the wake is cleared, so a stale one is not re-offered.
     */
    fun consume(): Boolean {
        val firedAt = _pending.getAndUpdate { null } ?: return false
        return clock() - firedAt <= freshnessMillis
    }
}

/**
 * How long a wake may sit unclaimed. Half a minute covers the app being brought to the front,
 * and is short enough that nothing arms the microphone long after the user spoke.
 */
const val DEFAULT_WAKE_FRESHNESS_MILLIS: Long = 30_000
