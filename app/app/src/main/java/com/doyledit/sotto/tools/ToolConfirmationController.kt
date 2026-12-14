// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import android.util.Log
import com.doyledit.sotto.notify.AlertSink
import com.doyledit.sotto.notify.AlertSlot
import com.doyledit.sotto.notify.SottoAlert
import com.doyledit.sotto.tools.control.Decision
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.launch

/**
 * The immutable state of the confirmation surface (the MVI shape from CLAUDE.md): the one
 * high-risk card currently shown, or null when nothing awaits the human. When several
 * invocations confirm at once the oldest is the head shown; the rest queue behind it.
 *
 * Arguments:
 *     pending: The confirmation request currently on screen, or null.
 *     asking: The oldest request being asked out loud, or null. The in-app card stays hidden for
 *         it (the question is the surface), but the wake popup draws a card with Send and
 *         Cancel beside the question so a tap also answers it.
 */
data class ToolConfirmationUiState(
    val pending: ConfirmationRequest? = null,
    val asking: ConfirmationRequest? = null,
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
 * When the owner is talking to sotto (in-app voice mode or the wake overlay), a card would defeat
 * the point of hands-free, so an open voice surface registers a [VoiceConfirmer] with
 * [registerVoice], and a request arriving while one is registered and [VoiceConfirmer.canAsk]
 * allows it is asked out loud instead: no card, no tray alert (docs/specs/tools.md section 3.4).
 * A typed turn, a hidden surface, or a locked phone keeps the card and its alert, and a question
 * the session hands back mid-way (muted, hidden, locked) moves to the card. Either way the decision lands in the
 * same pending entry, and the first decision wins: a late tap or a late spoken answer is ignored.
 *
 * Arguments:
 *     alerts: Where the waiting-confirmation alert goes; defaults to a sink that drops it.
 */
class ToolConfirmationController(
    private val alerts: AlertSink = AlertSink.None,
) : ConfirmationPrompter {
    private val lock = Any()
    private val queue = LinkedHashMap<String, Pending>()

    // Every open voice surface's confirmer, the most recently registered first.
    private val voices = ArrayDeque<VoiceConfirmer>()

    private val _state = MutableStateFlow(ToolConfirmationUiState())

    /** The card currently shown, or an empty state. */
    val state: StateFlow<ToolConfirmationUiState> = _state.asStateFlow()

    private val effectChannel = Channel<ToolConfirmationEffect>(Channel.BUFFERED)

    /** One-shot effects emitted when a decision is made. */
    val effects: Flow<ToolConfirmationEffect> = effectChannel.receiveAsFlow()

    /**
     * Offer confirmations to [session] while it is registered. Several surfaces can be open at
     * once (in-app voice mode and the wake overlay); a request goes to the first one, most
     * recently registered first, whose [VoiceConfirmer.canAsk] accepts it (its own spoken turn),
     * and to the card when none does. A request already being asked keeps its session.
     *
     * Arguments:
     *     session: The open voice surface's confirmer.
     */
    fun registerVoice(session: VoiceConfirmer) {
        synchronized(lock) {
            voices.remove(session)
            voices.addFirst(session)
        }
    }

    /**
     * Stop offering confirmations to a voice session.
     *
     * Arguments:
     *     session: The session that is going away; when given, only that session is
     *         unregistered, so a surface closing late cannot unregister another one. Null
     *         unregisters every session.
     */
    fun unregisterVoice(session: VoiceConfirmer? = null) {
        synchronized(lock) { if (session == null) voices.clear() else voices.remove(session) }
    }

    override suspend fun confirm(request: ConfirmationRequest): Decision {
        val deferred = CompletableDeferred<Decision>()
        // Asked outside the lock: the session's check reads the keyguard, a binder call.
        val spoken = synchronized(lock) { voices.toList() }.firstOrNull { canAskSafely(it, request) }
        val head =
            synchronized(lock) {
                queue[request.invocationId] = Pending(request, deferred, spoken = spoken != null)
                publishHead()
            }
        if (spoken == null) alertHead(head)
        return try {
            if (spoken == null) deferred.await() else askAloud(spoken, request, deferred)
        } finally {
            val (removed, next) =
                synchronized(lock) {
                    queue.remove(request.invocationId) to publishHead()
                }
            // A request still being spoken was never the card, so removing it changes nothing.
            if (removed?.spoken != true) alertHead(next)
        }
    }

    /**
     * Put a request the voice session handed back (muted, hidden, or locked mid-question) on the
     * card and in the tray, where it waits for a tap like any other.
     */
    private fun handToCard(invocationId: String) {
        val head =
            synchronized(lock) {
                val pending = queue[invocationId] ?: return
                queue[invocationId] = pending.copy(spoken = false)
                publishHead()
            }
        alertHead(head)
    }

    /** Fold a card tap into the pending invocation, resolving its suspended [confirm]. */
    fun onIntent(intent: ToolConfirmationIntent) {
        when (intent) {
            is ToolConfirmationIntent.Approve -> decide(intent.invocationId, Decision.APPROVED)
            is ToolConfirmationIntent.Deny -> decide(intent.invocationId, Decision.DENIED)
        }
    }

    /**
     * Ask [session] while also accepting a tap, returning whichever decides first. The question
     * is cancelled once a decision exists, so a tap silences it. A session that hands the request
     * back moves it to the card, and the wait continues there.
     */
    private suspend fun askAloud(
        session: VoiceConfirmer,
        request: ConfirmationRequest,
        deferred: CompletableDeferred<Decision>,
    ): Decision =
        coroutineScope {
            val asking =
                launch {
                    val answer = askSafely(session, request)
                    if (answer == null) handToCard(request.invocationId) else decide(request.invocationId, answer)
                }
            try {
                deferred.await()
            } finally {
                asking.cancel()
            }
        }

    /** Resolve [invocationId] with [decision] unless it was already decided. */
    private fun decide(
        invocationId: String,
        decision: Decision,
    ) {
        val pending = synchronized(lock) { queue[invocationId] } ?: return
        if (pending.deferred.complete(decision)) {
            effectChannel.trySend(ToolConfirmationEffect.Decided(invocationId, decision))
        }
    }

    /**
     * Publish the oldest queued request that is not being asked out loud as the visible card and
     * return it, so the caller can mirror it to the tray outside the lock rather than calling out
     * while holding it.
     */
    private fun publishHead(): ConfirmationRequest? {
        val head = queue.values.firstOrNull { !it.spoken }?.request
        _state.value =
            ToolConfirmationUiState(pending = head, asking = queue.values.firstOrNull { it.spoken }?.request)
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
        val spoken: Boolean,
    )
}

/** A session whose check fails cannot ask: the request goes to the card. */
@Suppress("TooGenericExceptionCaught")
private fun canAskSafely(
    session: VoiceConfirmer,
    request: ConfirmationRequest,
): Boolean =
    try {
        session.canAsk(request)
    } catch (failure: Exception) {
        Log.w(TAG, "could not check the voice session; using the card", failure)
        false
    }

/** A voice session that fails denies: nothing runs without a clear yes. */
@Suppress("TooGenericExceptionCaught")
private suspend fun askSafely(
    session: VoiceConfirmer,
    request: ConfirmationRequest,
): Decision? =
    try {
        session.ask(request)
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (failure: Exception) {
        Log.w(TAG, "spoken confirmation failed; denying", failure)
        Decision.DENIED
    }

private const val TAG = "SottoConfirm"
