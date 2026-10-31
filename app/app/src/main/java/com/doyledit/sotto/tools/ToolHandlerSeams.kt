// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.tools.control.CancelReason
import com.doyledit.sotto.tools.control.ControlMessage
import com.doyledit.sotto.tools.control.Decision
import com.doyledit.sotto.tools.control.Risk
import com.doyledit.sotto.tools.control.Ulid
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.sync.Mutex

/**
 * The live source of the phone's granted capabilities (docs/specs/tools.md section 4.3).
 * Read on connect and whenever the handler reports capabilities, so a grant change is
 * reflected in the next `caps.report` and the next defense-in-depth check. Backed on-device
 * by the runtime permission, notification-listener, and Shizuku state.
 */
fun interface CapabilityProvider {
    /** The capabilities the phone holds right now. */
    fun snapshot(): CapabilitySnapshot
}

/**
 * The phone's combined view of what a tool may do right now (docs/specs/tools.md sections
 * 2.1, 4.1): whether it is policy-enabled and what capabilities are granted. It composes the
 * [ToolPolicy] mirror and the [CapabilityProvider] into the single seam
 * [ToolInvocationHandler] gates on, so the handler's constructor stays narrow.
 */
interface ToolAvailability {
    /** Whether [tool] is currently policy-enabled on this phone. */
    fun isEnabled(tool: String): Boolean

    /** The capabilities the phone holds right now. */
    fun snapshot(): CapabilitySnapshot

    /**
     * Signals that an OS grant may have moved, so [snapshot] is worth re-reading and reporting
     * (section 4.3: the phone reports on connect "and whenever a grant changes"). Each signal is
     * a hint, not proof, since Android hands a permission result to the UI rather than to the
     * tool loop. Defaults to never, for a fixed capability source that cannot change.
     */
    val changes: Flow<Unit> get() = emptyFlow()

    companion object {
        /**
         * Compose a [ToolAvailability] from the policy mirror and the capability source.
         *
         * Arguments:
         *     policy: The phone's enablement mirror (the hard local veto).
         *     capabilities: The live granted-capability source.
         *     changes: Signals a grant may have moved; defaults to a source that never changes.
         */
        fun of(
            policy: ToolPolicy,
            capabilities: CapabilityProvider,
            changes: Flow<Unit> = emptyFlow(),
        ): ToolAvailability =
            object : ToolAvailability {
                override fun isEnabled(tool: String): Boolean = policy.isEnabled(tool)

                override fun snapshot(): CapabilitySnapshot = capabilities.snapshot()

                override val changes: Flow<Unit> = changes
            }
    }
}

/**
 * One high-risk tool call awaiting a human's decision, asked out loud when a voice session is
 * active and on a confirmation card otherwise (docs/specs/tools.md section 3.4). The handler
 * hands this to a [ConfirmationPrompter] and suspends on the answer; the barge-in and the 120 s
 * budget cancel that suspension.
 *
 * Everything here stays on the phone: [recipient], [arguments], and [readBack] carry the real
 * name and number, which never go to the Mac.
 *
 * Arguments:
 *     invocationId: The `tool_calls[].id` this decision correlates to.
 *     turnId: The agent turn the invocation belongs to.
 *     tool: The tool `name` about to run.
 *     risk: The canonical risk tier, so the card can style the warning.
 *     prompt: The Mac's plain-text one-liner (also the tray alert's text).
 *     recipient: Who the action reaches once the phone has resolved it (`Mom (mobile)
 *         +14155550123`, or the number), or null for a tool with no recipient.
 *     arguments: The resolved arguments, flattened to strings, so the card can show the message.
 *     readBack: The question a voice session speaks ("Text Mom's mobile: I'm on my way home.
 *         Send it?"), built on the phone from the tool, the recipient, and the arguments.
 */
data class ConfirmationRequest(
    val invocationId: String,
    val turnId: String,
    val tool: String,
    val risk: Risk,
    val prompt: String,
    val recipient: String? = null,
    val arguments: Map<String, String> = emptyMap(),
    val readBack: String = prompt,
)

/**
 * Asks a confirmation out loud and returns the owner's spoken decision (docs/specs/tools.md
 * section 3.4, spoken confirmation). A voice surface (in-app voice mode or the wake overlay)
 * registers one with [ToolConfirmationController.registerVoice] while it is open, so a text the
 * owner asked for hands-free is confirmed hands-free. Implementations answer DENIED for anything
 * short of a clear yes, and stop speaking and listening when the call is cancelled.
 */
fun interface VoiceConfirmer {
    /**
     * Whether this surface may ask [request] out loud right now. Checked when the request
     * arrives; a surface that may not (the turn was typed, the surface is hidden or muted, the
     * phone is locked) leaves the request to the card and its tray alert. Defaults to false, so
     * an implementation that forgets to override it fails safe to the card rather than skipping
     * the gate.
     */
    fun canAsk(request: ConfirmationRequest): Boolean = false

    /**
     * Speak [request]'s read-back, listen for the answer, and return it.
     *
     * Returns:
     *     [Decision.APPROVED] only for a clear spoken yes, or null when the surface could not ask
     *     after all (it was muted or hidden, or the phone locked, before an answer), which hands
     *     the request to the card.
     */
    suspend fun ask(request: ConfirmationRequest): Decision?
}

/**
 * Presents a confirmation card and suspends until the human decides (docs/specs/tools.md
 * section 3.4). The app's [ToolConfirmationController] implements this over an immutable UI
 * state and a Compose card; unit tests supply a fake that answers immediately. Cancellation
 * of the call (a barge-in `turn.cancel`, or the handler's 120 s timeout) must dismiss the
 * card, so implementations dismiss on cancellation.
 */
fun interface ConfirmationPrompter {
    /**
     * Show [request] and suspend until Approve or Deny; a cancelled call dismisses the card.
     *
     * Returns:
     *     The human's [Decision].
     */
    suspend fun confirm(request: ConfirmationRequest): Decision
}

/**
 * The phone's hard local veto over Shizuku-backed elevated tools (docs/specs/tools.md
 * sections 4.1 and 6.2). Wraps [ElevatedActionGate] over the live [ShizukuGrantState], so
 * the handler never executes an elevated tool the phone believes is not granted, even if the
 * Mac authority thought it was. Every decision is audited by the gate.
 */
fun interface ElevatedActionAuthorizer {
    /**
     * Decide whether the elevated [tool] may run now, recording the decision for audit.
     *
     * Arguments:
     *     tool: The Shizuku-backed tool `name`.
     *     invocationId: The invocation the decision correlates to.
     *
     * Returns:
     *     The [ElevatedActionDecision].
     */
    fun authorize(
        tool: String,
        invocationId: String,
    ): ElevatedActionDecision
}

/**
 * The tunable environment of a [ToolInvocationHandler]: the message-id source, the
 * timestamp source, and the human-wait budget. Defaults are the production values (ULID
 * ids, wall-clock seconds, the 120 s budget owned by the phone, docs/specs/tools.md
 * section 3.8); tests inject deterministic ids and a short budget.
 *
 * Arguments:
 *     ids: Supplies a fresh unique message id per frame.
 *     now: Supplies the Unix-seconds timestamp stamped on each frame.
 *     humanWaitMillis: The phone-owned confirmation timeout, 120 s by default.
 */
data class HandlerConfig(
    val ids: () -> String = Ulid::next,
    val now: () -> Double = { System.currentTimeMillis() / 1000.0 },
    val humanWaitMillis: Long = DEFAULT_HUMAN_WAIT_MILLIS,
) {
    companion object {
        /** The phone-owned human-wait budget for a confirmation (section 3.8): 120 s. */
        const val DEFAULT_HUMAN_WAIT_MILLIS: Long = 120_000L
    }
}

/**
 * Tracks the in-flight invocation coroutines grouped by `turn_id` so a `turn.cancel` tears
 * them all down and a late result for a cancelled turn is suppressed (docs/specs/tools.md
 * section 3.7). A single [Mutex]-free lock guards the maps, since [track] and [cancel] can
 * race the completion callback that removes a finished job from a different thread.
 */
internal class TurnRegistry {
    private val lock = Any()
    private val jobs = mutableMapOf<String, MutableSet<Job>>()
    private val cancelled = mutableSetOf<String>()

    /** Register [job] under [turnId], removing it from the group when it completes. */
    fun track(
        turnId: String,
        job: Job,
    ) {
        synchronized(lock) { jobs.getOrPut(turnId) { mutableSetOf() }.add(job) }
        job.invokeOnCompletion {
            synchronized(lock) { jobs[turnId]?.remove(job) }
        }
    }

    /** Mark [turnId] cancelled and cancel every in-flight job under it. */
    fun cancel(turnId: String) {
        val toCancel =
            synchronized(lock) {
                cancelled.add(turnId)
                jobs.remove(turnId)?.toList().orEmpty()
            }
        toCancel.forEach { it.cancel() }
    }

    /** Whether [turnId] has been cancelled, so a straggler result must be dropped. */
    fun isCancelled(turnId: String): Boolean = synchronized(lock) { turnId in cancelled }
}

/** The `caps.report` and cancel-frame reasons the handler emits, for readability. */
internal fun cancelFrame(
    config: HandlerConfig,
    turnId: String,
    reason: CancelReason,
): ControlMessage.TurnCancel =
    ControlMessage.TurnCancel(
        id = config.ids(),
        turnId = turnId,
        ts = config.now(),
        reason = reason,
    )

/** Map an elevated-action block reason onto the `unavailable` outcome and its code. */
internal fun ElevatedActionBlockReason.toUnavailable(): ToolOutcome.Unavailable =
    when (this) {
        ElevatedActionBlockReason.GrantMissing -> ToolOutcome.Unavailable("permission_missing")
        ElevatedActionBlockReason.ShizukuUnavailable -> ToolOutcome.Unavailable("shizuku_unavailable")
    }
