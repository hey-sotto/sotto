// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.doyledit.sotto.assist.AssistInvocations
import com.doyledit.sotto.assist.AssistMode

/**
 * Bridges an assist gesture to the conversation screen (issue #289). The gesture lands in
 * [com.doyledit.sotto.MainActivity] before any screen exists, so it waits in the
 * [AssistInvocations] latch until this effect claims it, exactly the way a spotted "Hey Sotto"
 * does ([WakeWordHandoff]).
 *
 * A voice invocation opens the full-screen voice loop, which is what the user summoned the
 * assistant for. A gesture that asked for the keyboard instead is honored by doing nothing
 * beyond having brought the app up at its composer. Either way the invocation is claimed once,
 * so a recomposition cannot open voice mode twice off one gesture, and a stale one (the task
 * resumed from recents long after) is dropped by the latch rather than arming the microphone.
 *
 * Arguments:
 *     voiceModeActive: Whether the full-screen voice loop is already open.
 *     onVoiceAssist: Enters voice mode; called once per voice invocation.
 */
@Composable
internal fun AssistHandoff(
    voiceModeActive: Boolean,
    onVoiceAssist: () -> Unit,
) {
    val pending by AssistInvocations.shared.pending.collectAsStateWithLifecycle()
    LaunchedEffect(pending) {
        if (pending == null) return@LaunchedEffect
        if (shouldEnterVoiceMode(AssistInvocations.shared.consume(), voiceModeActive)) onVoiceAssist()
    }
}

/**
 * Whether a claimed invocation should open the full-screen voice loop. Null (nothing pending, or
 * a stale invocation the latch dropped) and a keyboard-hinted gesture both mean "leave the screen
 * as it is", and so does an invocation arriving while voice mode is already open, which the user
 * would experience as a working microphone being torn down and rebuilt under them.
 *
 * Arguments:
 *     mode: What the latch handed over, or null when it handed over nothing.
 *     voiceModeActive: Whether the full-screen voice loop is already open.
 */
internal fun shouldEnterVoiceMode(
    mode: AssistMode?,
    voiceModeActive: Boolean,
): Boolean = mode == AssistMode.VOICE && !voiceModeActive
