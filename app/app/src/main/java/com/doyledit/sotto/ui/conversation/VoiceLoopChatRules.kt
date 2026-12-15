// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import com.doyledit.sotto.chat.CHAT_GONE_NOTICE
import com.doyledit.sotto.chat.ConversationUiState
import com.doyledit.sotto.chat.PROJECT_GONE_NOTICE
import com.doyledit.sotto.transport.LinkStatus

// The voice loop's rules for the conversation's chat (issue #444), pulled out of
// rememberVoiceLoop so they can be tested without Compose. In-app voice mode and the wake
// overlay share them.

/** Said when a spoken turn arrives while a chat opened from the drawer is still loading. */
internal const val SPOKEN_CHAT_LOADING = "One moment, that chat is still loading."

/** Said when a spoken turn cannot reach the Mac and the phone has no model of its own. */
internal const val SPOKEN_MAC_UNREACHABLE = "I can't reach your Mac right now."

/** Said when a spoken turn is refused for any other reason. */
internal const val SPOKEN_NOT_SENT = "I couldn't send that. Try again in a moment."

/** Said when the chat a spoken turn went to is gone from the Mac. */
internal const val SPOKEN_CHAT_GONE = "That chat is gone from your Mac. Say it again to start a new one."

/** Said when the project a new spoken chat was started in is gone from the Mac. */
internal const val SPOKEN_PROJECT_GONE = "That project is gone from your Mac. Say it again to start a new chat."

/**
 * Whether hands-free may keep the mic open now. It stays closed while an opened chat loads, so
 * nothing can be said into a conversation that cannot take a turn yet; the listen effect is
 * keyed on the load, so the mic reopens by itself once the chat's messages are in.
 *
 * Arguments:
 *     muted: Whether the owner muted the mic.
 *     showSettings: Whether the voice settings sheet is open.
 *     phase: The loop's phase.
 *     chatLoading: Whether a chat opened from the drawer is still loading.
 */
internal fun mayListen(
    muted: Boolean,
    showSettings: Boolean,
    phase: VoicePhase,
    chatLoading: Boolean,
): Boolean = !muted && !showSettings && phase == VoicePhase.Listening && !chatLoading

/**
 * Whether a push-to-talk hold may open the mic now: only in push-to-talk, not during a spoken
 * confirmation, from rest or over a playing reply (a barge-in), and not while an opened chat
 * loads.
 *
 * Arguments:
 *     handsFree: Whether the loop is in hands-free mode.
 *     confirming: Whether a spoken tool confirmation owns the mic.
 *     phase: The loop's phase.
 *     chatLoading: Whether a chat opened from the drawer is still loading.
 */
internal fun mayHoldToTalk(
    handsFree: Boolean,
    confirming: Boolean,
    phase: VoicePhase,
    chatLoading: Boolean,
): Boolean =
    !handsFree &&
        !confirming &&
        !chatLoading &&
        (phase == VoicePhase.Idle || phase == VoicePhase.Speaking)

/**
 * What to say when the conversation will not take a spoken turn, read after the utterance was
 * put in the draft and before the loop commits to Thinking. A refused send never starts a turn,
 * so a loop that waited for one would sit in Thinking for good.
 *
 * Arguments:
 *     state: The conversation state with the utterance as its draft.
 *
 * Returns:
 *     The line to speak, or null when the turn can be sent.
 */
internal fun refusedSpokenTurn(state: ConversationUiState): String? =
    when {
        state.canSend -> null
        state.loadingChatId != null -> SPOKEN_CHAT_LOADING
        state.linkStatus == LinkStatus.Offline && !state.edgeFallbackReady -> SPOKEN_MAC_UNREACHABLE
        else -> SPOKEN_NOT_SENT
    }

/**
 * [refusedSpokenTurn], except that the phone's quick commands run before the refusal: a request
 * the fast path will take needs neither the Mac nor a phone model. [fastPathApplies] is asked only
 * when the send would be refused, so an online turn plans its quick command once, inside the send.
 *
 * Arguments:
 *     state: The conversation state with the utterance as its draft.
 *     fastPathApplies: Whether the fast path would take this utterance right now.
 *
 * Returns:
 *     The line to speak, or null when the turn can be sent.
 */
internal suspend fun refusalUnlessQuick(
    state: ConversationUiState,
    fastPathApplies: suspend () -> Boolean,
): String? = refusedSpokenTurn(state)?.takeUnless { fastPathApplies() }

/**
 * What to say when a spoken turn failed, or null to stay silent as before. Only a chat or project
 * gone from the Mac is spoken: the words the owner said are not sent, and voice mode shows no
 * banner.
 *
 * Arguments:
 *     error: The conversation's error after the turn.
 */
internal fun spokenFailure(error: String?): String? =
    when (error) {
        CHAT_GONE_NOTICE -> SPOKEN_CHAT_GONE
        PROJECT_GONE_NOTICE -> SPOKEN_PROJECT_GONE
        else -> null
    }

/**
 * Whether the speech that just finished reopens the mic in push-to-talk for one spoken answer.
 * In the wake popup that is after every reply, so it never needs a hold. Elsewhere only when the
 * reply asked the owner something. Either way it must have been a reply (not a line said instead
 * of one, such as a refusal), and a push-to-talk hold could open the mic now. A refusal after a
 * reply that asked something must not reopen it: that question was asked before the refusal,
 * and an answer would be refused again.
 *
 * Arguments:
 *     reply: The conversation's last reply.
 *     handsFree: Whether the loop is in hands-free mode, which reopens through its listen effect.
 *     heardAReply: Whether the speech that finished was that reply.
 *     showSettings: Whether the voice settings sheet is open.
 *     confirming: Whether a spoken tool confirmation owns the mic.
 *     chatLoading: Whether a chat opened from the drawer is still loading.
 *     popup: Whether this is the wake popup, whose every listen is hands-free.
 */
@Suppress("LongParameterList") // one flag per condition the rule reads
internal fun reopensForFollowUp(
    reply: String,
    handsFree: Boolean,
    heardAReply: Boolean,
    showSettings: Boolean,
    confirming: Boolean,
    chatLoading: Boolean,
    popup: Boolean,
): Boolean =
    heardAReply &&
        !showSettings &&
        mayHoldToTalk(handsFree, confirming, VoicePhase.Speaking, chatLoading) &&
        (popup || phaseAfterReply(reply, handsFree) == VoicePhase.Listening)

/**
 * Whether the resting mic button is a tap rather than a hold. The wake popup never needs push to
 * talk: its button starts the same hands-free listen a follow-up does (ends on silence, back to the
 * button). In-app voice mode and the chat mic keep the owner's input mode.
 *
 * Arguments:
 *     popup: Whether this is the wake popup.
 *     handsFree: Whether the loop is in hands-free mode, which has no talk button at all.
 */
internal fun tapsToTalk(
    popup: Boolean,
    handsFree: Boolean,
): Boolean = popup && !handsFree

/**
 * The phase a voice surface starts in. The wake overlay and the assist gesture open it with
 * no tap, so it listens at once in either input mode; in-app voice mode rests where its mode
 * does (hands-free listens, push-to-talk waits for the button).
 *
 * Arguments:
 *     listenOnOpen: Whether this surface was opened by the wake word or an assist gesture.
 *     handsFree: Whether the loop is in hands-free mode.
 */
internal fun openingPhase(
    listenOnOpen: Boolean,
    handsFree: Boolean,
): VoicePhase = if (listenOnOpen || handsFree) VoicePhase.Listening else VoicePhase.Idle

/**
 * Whether the opening listen is a one-shot in push-to-talk: the mic opens hands-free once and
 * closes after the follow-up silence window, so a popup nobody speaks to goes back to the button.
 *
 * Arguments:
 *     listenOnOpen: Whether this surface was opened by the wake word or an assist gesture.
 *     handsFree: Whether the loop is in hands-free mode.
 */
internal fun opensAsOneShotListen(
    listenOnOpen: Boolean,
    handsFree: Boolean,
): Boolean = listenOnOpen && !handsFree
