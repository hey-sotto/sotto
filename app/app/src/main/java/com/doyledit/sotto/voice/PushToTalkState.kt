// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

/**
 * Where a push-to-talk turn is in the voice loop (the subset of the CLAUDE.md state
 * machine this slice owns).
 *
 * [Idle] is the resting state. [Listening] is active capture while the button is held.
 * [Transcribing] is the window after the body closed and before the transcript returns.
 * The wider loop's Thinking, Speaking, and Executing states arrive with later issues.
 */
enum class PushToTalkPhase { Idle, Listening, Transcribing }

/**
 * The immutable state the push-to-talk UI renders (the MVI shape from CLAUDE.md).
 *
 * [transcript] holds the text of the last completed turn (null until one lands, cleared
 * when a new capture starts). [error] carries a failed upload's message, cleared on the
 * next press.
 */
data class PushToTalkUiState(
    val phase: PushToTalkPhase = PushToTalkPhase.Idle,
    val transcript: String? = null,
    val error: String? = null,
)

/**
 * User intents for the push-to-talk control. The UI sends these down; the ViewModel is
 * the only place that mutates state in response (unidirectional data flow).
 */
sealed interface PushToTalkIntent {
    /** The talk button went down: open capture. */
    data object Press : PushToTalkIntent

    /** The talk button came up: close the uplink body and transcribe. */
    data object Release : PushToTalkIntent

    /** Abort the turn (barge-in or dismissal): stop capture and any in-flight upload. */
    data object Cancel : PushToTalkIntent
}
