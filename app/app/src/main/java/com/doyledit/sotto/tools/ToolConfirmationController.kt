// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.notify.AlertSink
import com.doyledit.sotto.notify.AlertSlot
import com.doyledit.sotto.notify.SottoAlert
import com.doyledit.sotto.tools.control.Decision
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.receiveAsFlow

/**
 * The immutable state of the confirmation surface (the MVI shape from CLAUDE.md): the one
 * high-risk card currently shown, or null when nothing awaits the human. When several
 * invocations confirm at once the oldest is the head shown; the rest queue behind it.
 *
 * Arguments:
 *     pending: The confirmation request currently on screen, or null.
 */
data class ToolConfirmationUiState(
    val pending: ConfirmationRequest? = null,
)

/** A one-shot user action on the confirmation card (MVI intent). */
sealed interface ToolConfirmationIntent {
    /** Approve the invocation, letting the tool run. */
    data class Approve(val invocationId: String) : ToolConfirmationIntent

    /** Deny the invocation; the phone reports `denied` and does not run the tool. */
    data class Deny(val invocationId: String) : ToolConfirmationIntent
}

/** A one-shot effect emitted after a decision, for the UI to react to (haptics, sound). */
sealed interface ToolConfirmationEffect {
    /** The human decided [decision] for [invocationId]. */
    data class Decided(val invocationId: String, val decision: Decision) : ToolConfirmationEffect
}

/**
 * The [ConfirmationPrompter] the app supplies to [ToolInvocationHandler], bridging the
 * handler's suspended `confirm` call to the on-screen Material 3 card (docs/specs/tools.md
 * section 3.4). [confirm] enqueues the request, publishes the head as [state], and suspends
 * on the human's tap; Approve or Deny resolves it. A cancelled `confirm` (the handler's
 * 120 s timeout, or a barge-in `turn.cancel`) removes the request and dismisses the card in
 * its `finally`, so the card never outlives the invocation.
 *
 * This is a plain class, not a `ViewModel`: it is held by the process-scoped [ToolLoop] so the
 * background [com.doyledit.sotto.ToolLoopService] and the confirmation card share one instance.
 * The card obtains it from `ToolLoop.getInstance(context).confirmation`, collects [state], and
 * routes taps through [onIntent]; a `ViewModel` (scoped to a screen's store) could not be
 * shared with the service. One immutable [ToolConfirmationUiState] is exposed as a [StateFlow];
 * one-shot effects travel on a separate [effects] channel, matching the app's
 * unidirectional-state convention (CLAUDE.md).
 *
 * The card alone is not enough when the app is backgrounded: nobody sees it, and the phone's
 * 120 s budget is already running. So the head of the queue is mirrored to [alerts] as a
 * [SottoAlert.ActionNeeded] notification (issue #301), which the alert center suppresses while
 * the app is on screen and clears the moment the confirmation resolves, is cancelled, or is
 * replaced by the next queued card.
 *
 * Arguments:
 *     alerts: Where the waiting-confirmation alert goes; defaults to a sink that drops it.
 */
class ToolConfirmationController(
    private val alerts: AlertSink = AlertSink.None,
) : ConfirmationPrompter {
    private val lock = Any()
    private val queue = LinkedHashMap<String, Pending>()

    private val _state = MutableStateFlow(ToolConfirmationUiState())

    /** The card currently shown, or an empty state. */
    val state: StateFlow<ToolConfirmationUiState> = _state.asStateFlow()

    private val effectChannel = Channel<ToolConfirmationEffect>(Channel.BUFFERED)

    /** One-shot effects emitted when a decision is made. */
    val effects: Flow<ToolConfirmationEffect> = effectChannel.receiveAsFlow()

    override suspend fun confirm(request: ConfirmationRequest): Decision {
        val deferred = CompletableDeferred<Decision>()
        val head =
            synchronized(lock) {
                queue[request.invocationId] = Pending(request, deferred)
                publishHead()
            }
        alertHead(head)
        return try {
            deferred.await()
        } finally {
            val next =
                synchronized(lock) {
                    queue.remove(request.invocationId)
                    publishHead()
                }
            alertHead(next)
        }
    }

    /** Fold a card tap into the pending invocation, resolving its suspended [confirm]. */
    fun onIntent(intent: ToolConfirmationIntent) {
        val (invocationId, decision) =
            when (intent) {
                is ToolConfirmationIntent.Approve -> intent.invocationId to Decision.APPROVED
                is ToolConfirmationIntent.Deny -> intent.invocationId to Decision.DENIED
            }
        val pending = synchronized(lock) { queue[invocationId] }
        if (pending != null) {
            pending.deferred.complete(decision)
            effectChannel.trySend(ToolConfirmationEffect.Decided(invocationId, decision))
        }
    }

    /**
     * Publish the oldest queued request as the visible card and return it, so the caller can
     * mirror it to the tray outside the lock rather than calling out while holding it.
     */
    private fun publishHead(): ConfirmationRequest? {
        val head = queue.values.firstOrNull()?.request
        _state.value = ToolConfirmationUiState(pending = head)
        return head
    }

    /** Mirror the visible card to the tray: the head as an alert, or nothing showing. */
    private fun alertHead(head: ConfirmationRequest?) {
        if (head == null) {
            alerts.resolve(AlertSlot.ACTION_NEEDED)
        } else {
            alerts.raise(SottoAlert.ActionNeeded(head.tool, head.prompt))
        }
    }

    private data class Pending(
        val request: ConfirmationRequest,
        val deferred: CompletableDeferred<Decision>,
    )
}
