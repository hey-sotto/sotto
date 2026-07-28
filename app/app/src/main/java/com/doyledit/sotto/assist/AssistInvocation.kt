// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.assist

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.getAndUpdate

/** How an assist gesture asked Sotto to open: with the microphone live, or at the composer. */
enum class AssistMode { VOICE, TEXT }

/** An assist gesture waiting to be honored: what it asked for, and when it fired. */
data class AssistInvocation(
    val mode: AssistMode,
    val atMillis: Long,
)

/**
 * The pure mapping from an incoming intent's action to the way Sotto should open (issue #289,
 * part of the voice-invocation epic #282).
 *
 * Three system actions reach a registered assistant, and all three mean the same thing here:
 * the user summoned the assistant from outside the app (a long-press of home, the power-button
 * gesture, a headset button, a keyguard voice affordance) and expects it to start listening.
 * The one exception is the keyboard hint the platform sets when the gesture explicitly asked
 * for typed input (`EXTRA_ASSIST_INPUT_HINT_KEYBOARD`): that opens the composer instead, so a
 * user who asked to type is not met with an open microphone.
 *
 * The mapping is a pure function of the action rather than a method on `Intent` so it is
 * exercised in plain JVM tests, where an `Intent` is only a stub.
 */
object AssistIntents {
    /** The assist gesture (long-press home, or the platform's assist affordance). */
    const val ACTION_ASSIST = "android.intent.action.ASSIST"

    /** The legacy voice-command action, still sent by some headsets and launchers. */
    const val ACTION_VOICE_COMMAND = "android.intent.action.VOICE_COMMAND"

    /** The voice-assist action, sent by the keyguard and power-button voice affordances. */
    const val ACTION_VOICE_ASSIST = "android.intent.action.VOICE_ASSIST"

    /** The actions that mean "the assistant was summoned". */
    private val ASSIST_ACTIONS = setOf(ACTION_ASSIST, ACTION_VOICE_COMMAND, ACTION_VOICE_ASSIST)

    /**
     * How Sotto should open for [action], or null when this is not an assist invocation at all
     * (an ordinary launcher start, a notification tap, or an activity recreated with no action).
     *
     * Arguments:
     *     action: The incoming intent's action.
     *     keyboardHint: Whether the gesture asked for typed input rather than speech.
     */
    fun modeFor(
        action: String?,
        keyboardHint: Boolean = false,
    ): AssistMode? {
        if (action !in ASSIST_ACTIONS) return null
        return if (keyboardHint) AssistMode.TEXT else AssistMode.VOICE
    }
}

/**
 * The latch between the activity's intent handling and the composition (issue #289), the assist
 * counterpart of [com.doyledit.sotto.voice.WakeWordEvents]. An assist intent lands in
 * `onCreate`/`onNewIntent`, before any screen is composed, so the invocation waits here until a
 * composition claims it.
 *
 * Two rules keep that from surprising the user:
 *
 * - [consume] hands the invocation to exactly one caller, so a recomposition cannot open voice
 *   mode twice off a single gesture.
 * - An invocation goes stale after [freshnessMillis]. An assist-launched task keeps its launch
 *   intent, so resuming it from recents much later re-delivers the same assist to `onCreate`;
 *   honoring that would drop the user into a live microphone they did not ask for just then. A
 *   stale invocation is dropped, not held.
 *
 * Arguments:
 *     freshnessMillis: How long a pending invocation may wait before it is dropped instead.
 *     clock: Wall-clock milliseconds, injected for tests.
 */
class AssistInvocations(
    private val freshnessMillis: Long = DEFAULT_ASSIST_FRESHNESS_MILLIS,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    private val _pending = MutableStateFlow<AssistInvocation?>(null)

    /** The invocation waiting to be honored, or null when none is. */
    val pending: StateFlow<AssistInvocation?> = _pending.asStateFlow()

    /**
     * Record that the assistant was summoned, replacing any invocation still waiting.
     *
     * Arguments:
     *     mode: How the gesture asked Sotto to open.
     */
    fun signal(mode: AssistMode) {
        _pending.value = AssistInvocation(mode, clock())
    }

    /**
     * Claim the pending invocation. Returns its mode only for the caller that got it, and only
     * while the invocation is still fresh; either way it is cleared, so a stale one is not
     * re-offered.
     */
    fun consume(): AssistMode? {
        val invocation = _pending.getAndUpdate { null } ?: return null
        return invocation.mode.takeIf { clock() - invocation.atMillis <= freshnessMillis }
    }

    companion object {
        /**
         * The process-wide latch: the activity signals it, the conversation screen consumes it.
         */
        val shared: AssistInvocations = AssistInvocations()
    }
}

/**
 * How long an assist invocation may sit unclaimed. The system starts the activity itself, so
 * the wait is normally a few hundred milliseconds; the window only has to be long enough to
 * survive a cold start, and short enough that a task resumed from recents much later is not
 * treated as a fresh gesture.
 */
const val DEFAULT_ASSIST_FRESHNESS_MILLIS: Long = 15_000
