// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.withTimeoutOrNull

/** How long a reply waits for the Kokoro voice to finish loading before it gives up on speaking. */
const val VOICE_LOAD_WAIT_MILLIS: Long = 3_000L

/**
 * Wait for the on-device voice to be loaded, at most [boundMillis]. `OnDeviceTts.speak` and
 * `startStreaming` return silently while the voice loads, and a phone-handled reply arrives long
 * before a Mac reply would, so the reply effect waits here instead of dropping it.
 *
 * Arguments:
 *     loaded: Whether the voice is loaded (`OnDeviceTts.isLoaded`).
 *     boundMillis: The longest wait.
 *
 * Returns:
 *     True when the voice is loaded, false when the bound ran out first.
 */
suspend fun awaitVoiceLoaded(
    loaded: StateFlow<Boolean>,
    boundMillis: Long = VOICE_LOAD_WAIT_MILLIS,
): Boolean = withTimeoutOrNull(boundMillis) { loaded.first { it } } != null
