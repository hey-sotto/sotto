// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.tools.control.CancelReason
import com.doyledit.sotto.tools.control.ControlMessage
import com.doyledit.sotto.tools.control.ControlStream
import com.doyledit.sotto.tools.control.Decision
import com.doyledit.sotto.tools.control.ResultStatus
import com.doyledit.sotto.tools.control.Risk
import com.doyledit.sotto.tools.control.ToolError
import com.doyledit.sotto.voice.SpokenConfirmation
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.supervisorScope
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonPrimitive

/**
 * The phone-side tool handler (docs/specs/tools.md section 3). It reads [ControlMessage]s
 * from the sidecar control stream and, for each `tool.invoke`:
 *
 *  1. runs the defense-in-depth check that the tool is policy-enabled and its capability is
 *     granted, replying `unavailable` otherwise (section 2.1, Appendix B),
 *  2. for a confirming tool (or any high-risk tool, as a hard local veto), emits
 *     `tool.confirm_request`, awaits the human on a 120 s budget, emits
 *     `tool.confirm_decision`, and replies `denied` on a Deny or `timeout` on expiry,
 *  3. executes the mapped device action (routing Shizuku-backed tools through the elevated
 *     gate) and replies with exactly one terminal `tool.result`.
 *
 * A `turn.cancel` tears down every in-flight invocation for that turn and suppresses any
 * late result (section 3.7); the same [cancelTurn] is the seam the voice barge-in calls to
 * abandon a turn the phone initiated. The very first frame on connect is `caps.report`, the
 * phone's granted-capability snapshot, which is what opens the stream on the wire (4.3).
 *
 * Each invocation runs in its own child coroutine of the [run] supervisor scope, so one
 * failing or cancelled invocation never disturbs another, matching the app's per-state
 * coroutine-scope convention (CLAUDE.md).
 *
 * Arguments:
 *     stream: The typed control stream to the Mac, bound to one verified peer.
 *     availability: The phone's local policy mirror and granted-capability source (the hard
 *         local veto plus the `caps.report` snapshot).
 *     executor: Runs the mapped device action for a cleared invocation.
 *     prompter: Presents the confirmation card and returns the human's decision.
 *     elevated: The Shizuku elevated-action veto for high-risk device tools.
 *     config: The message-id, timestamp, and human-wait environment.
 */
class ToolInvocationHandler(
    private val stream: ControlStream,
    private val availability: ToolAvailability,
    private val executor: DeviceToolExecutor,
    private val prompter: ConfirmationPrompter,
    private val elevated: ElevatedActionAuthorizer,
    private val config: HandlerConfig = HandlerConfig(),
) {
    private val registry = TurnRegistry()

    // The last snapshot put on the wire, so a change signal that moved no grant is not re-reported.
    // Written by the opening report before the change collector starts, then only by that single
    // collector coroutine; volatile for visibility across the dispatchers they may run on.
    @Volatile
    private var lastReported: CapabilitySnapshot? = null

    companion object {
        /**
         * The phone's own high-risk floor: tools that MUST prompt for per-use confirmation
         * regardless of the risk the Mac reports in the `tool.invoke` frame. Defense in depth
         * against a buggy or compromised Mac that downgrades a high-risk tool below
         * confirmation. Per tools.md sections 5-6, risk is a static property of the tool (the
         * section 6 table), not a per-call field the sender may lower, so the phone enforces
         * its own floor. Covers every high-risk phone tool: the Shizuku-backed set plus the
         * messaging tools that are high-risk without Shizuku.
         */
        val LOCALLY_HIGH_RISK_TOOLS: Set<String> =
            ElevatedActionGate.SHIZUKU_BACKED_TOOLS + setOf("send_sms", "place_call")
    }

    /**
     * Run the inbound loop until the stream ends. Reports capabilities first (the opening
     * frame) and keeps re-reporting them for as long as the connection lives, then dispatches
     * each inbound message, launching a child coroutine per invocation so confirmations and
     * device actions never block the reader.
     */
    suspend fun run() =
        supervisorScope {
            reportCapabilities()
            // Re-probe on each change signal, reporting only a snapshot that differs from the one
            // already on the wire. A signal is a hint that a grant may have moved (a permission
            // dialog closed, the Shizuku state settled), not proof that it did, so an unchanged
            // snapshot is dropped: the Mac's caps cache would not move, and every report it does
            // accept is an audited permission_grants row (section 7.2).
            val reporter =
                launch {
                    availability.changes.collect {
                        if (availability.snapshot() != lastReported) reportCapabilities()
                    }
                }
            while (isActive) {
                val message = stream.receive() ?: break
                dispatch(message, this)
            }
            // The stream is done; there is nothing left to report to.
            reporter.cancel()
        }

    /**
     * Send the current granted-capability snapshot as `caps.report` (section 4.3). Called once
     * on connect, and again by [run]'s change collector whenever an OS grant or the Shizuku
     * state actually moves.
     */
    suspend fun reportCapabilities() {
        val snapshot = availability.snapshot()
        lastReported = snapshot
        stream.send(snapshot.toReport(config.ids(), config.now()))
    }

    /**
     * Abandon [turnId] locally and tell the Mac (section 3.7). This is the phone-initiated
     * path the voice barge-in wires into: it tears down the turn's in-flight invocations and
     * suppresses their results, then emits `turn.cancel` upstream.
     *
     * Arguments:
     *     turnId: The turn to abandon.
     *     reason: Why (defaults to `barge_in`, the voice case).
     */
    suspend fun cancelTurn(
        turnId: String,
        reason: CancelReason = CancelReason.BARGE_IN,
    ) {
        registry.cancel(turnId)
        stream.send(cancelFrame(config, turnId, reason))
    }

    private fun dispatch(
        message: ControlMessage,
        scope: CoroutineScope,
    ) {
        when (message) {
            is ControlMessage.ToolInvoke -> {
                val job = scope.launch { handleInvoke(message) }
                registry.track(message.turnId, job)
            }
            is ControlMessage.TurnCancel -> registry.cancel(message.turnId)
            else -> Unit // confirm/result/caps frames are phone-to-Mac; ignore if echoed back.
        }
    }

    private suspend fun handleInvoke(invoke: ControlMessage.ToolInvoke) {
        // Drop a tool.invoke that arrives after its turn's cancel before running the
        // side-effecting device action, so a cancelled turn never fires the action at all. The
        // post-evaluate guard below still suppresses a result whose turn was cancelled mid-flight.
        if (registry.isCancelled(invoke.turnId)) return
        val evaluated = evaluate(invoke)
        if (registry.isCancelled(invoke.turnId)) return
        stream.send(evaluated.toResult(invoke, config))
    }

    private suspend fun evaluate(invoke: ControlMessage.ToolInvoke): Evaluated {
        val block = precheck(invoke)
        if (block != null) return block
        val needsConfirmation =
            invoke.requiresConfirmation ||
                invoke.risk == Risk.HIGH ||
                invoke.tool in LOCALLY_HIGH_RISK_TOOLS
        // Resolve before asking: a contact that is ambiguous or unknown is refused with no card, and
        // the card that does appear names who the message or call will really reach.
        return when (val preparation = executor.prepareGuarded(invoke)) {
            is ToolPreparation.Rejected -> preparation.failure.toEvaluated()
            is ToolPreparation.Unavailable -> ToolOutcome.Unavailable(preparation.code).toEvaluated()
            is ToolPreparation.Ready -> {
                val ready = invoke.copy(arguments = preparation.arguments)
                if (needsConfirmation) {
                    confirmedPath(ready, preparation.recipient)
                } else {
                    executeGuarded(ready).toEvaluated()
                }
            }
        }
    }

    private fun precheck(invoke: ControlMessage.ToolInvoke): Evaluated? =
        when {
            !availability.isEnabled(invoke.tool) ->
                Evaluated.unavailable("not_enabled", "The tool is not enabled on this device.")
            !availability.snapshot().available(invoke.tool) ->
                Evaluated.unavailable("permission_missing", "The required permission is not granted.")
            else -> null
        }

    private suspend fun confirmedPath(
        invoke: ControlMessage.ToolInvoke,
        recipient: String?,
    ): Evaluated {
        stream.send(
            ControlMessage.ToolConfirmRequest(
                id = config.ids(),
                turnId = invoke.turnId,
                ts = config.now(),
                invocationId = invoke.invocationId,
                prompt = invoke.summary,
            ),
        )
        val decision =
            withTimeoutOrNull(config.humanWaitMillis) { prompter.confirm(invoke.toConfirmationRequest(recipient)) }
                ?: return Evaluated(
                    ResultStatus.TIMEOUT,
                    error = ToolError("confirmation_timeout", "No decision within the confirmation window."),
                )
        stream.send(
            ControlMessage.ToolConfirmDecision(
                id = config.ids(),
                turnId = invoke.turnId,
                ts = config.now(),
                invocationId = invoke.invocationId,
                decision = decision,
            ),
        )
        return decidedOutcome(invoke, decision)
    }

    private suspend fun decidedOutcome(
        invoke: ControlMessage.ToolInvoke,
        decision: Decision,
    ): Evaluated =
        if (decision == Decision.DENIED) {
            Evaluated(
                ResultStatus.DENIED,
                error = ToolError("user_denied", "The user declined the confirmation."),
                decision = decision,
            )
        } else {
            executeGuarded(invoke).toEvaluated(decision)
        }

    private suspend fun executeGuarded(invoke: ControlMessage.ToolInvoke): ToolOutcome {
        if (invoke.tool in ElevatedActionGate.SHIZUKU_BACKED_TOOLS) {
            val decision = elevated.authorize(invoke.tool, invoke.invocationId)
            if (decision is ElevatedActionDecision.Block) return decision.reason.toUnavailable()
        }
        return runCatching { executor.execute(invoke.tool, invoke.arguments) }
            .getOrElse { failure ->
                if (failure is CancellationException) throw failure
                // A non-Exception Throwable (an Error, e.g. OOM) is unrecoverable; propagate it
                // rather than masking it as a Failed tool result. Only genuine Exceptions map to a
                // terminal error result the Mac can act on.
                if (failure !is Exception) throw failure
                ToolOutcome.Failed("execution_failed", failure.message ?: "The tool action failed.")
            }
    }
}

/**
 * The resolved terminal state of one invocation before it is stamped into a `tool.result`
 * frame: the status, the tool output or the error, and the human decision if one was made
 * (kept only for readability of the audit path).
 */
internal data class Evaluated(
    val status: ResultStatus,
    val output: JsonElement? = null,
    val error: ToolError? = null,
    val decision: Decision? = null,
) {
    /** Build the single terminal `tool.result` for [invoke] from this state. */
    fun toResult(
        invoke: ControlMessage.ToolInvoke,
        config: HandlerConfig,
    ): ControlMessage.ToolResult =
        ControlMessage.ToolResult(
            id = config.ids(),
            turnId = invoke.turnId,
            ts = config.now(),
            invocationId = invoke.invocationId,
            status = status,
            output = output,
            error = error,
        )

    companion object {
        /** An `unavailable` terminal with an explanatory error code (Appendix B). */
        fun unavailable(
            code: String,
            message: String,
        ): Evaluated = Evaluated(ResultStatus.UNAVAILABLE, error = ToolError(code, message))
    }
}

/** Map a device-action [ToolOutcome] onto an [Evaluated] terminal, carrying any decision. */
internal fun ToolOutcome.toEvaluated(decision: Decision? = null): Evaluated =
    when (this) {
        is ToolOutcome.Ok -> Evaluated(ResultStatus.OK, output = output, decision = decision)
        is ToolOutcome.Failed ->
            Evaluated(
                ResultStatus.ERROR,
                output = JsonNull,
                error = ToolError(code, PhoneNumberMask.mask(message)),
                decision = decision,
            )
        is ToolOutcome.Unavailable ->
            Evaluated(
                ResultStatus.UNAVAILABLE,
                error = ToolError(code, "The tool is unavailable."),
                decision = decision,
            )
    }

/**
 * Run [DeviceToolExecutor.prepare] for [invoke], turning a thrown exception into the same
 * `execution_failed` result [ToolInvocationHandler] gives a throwing [DeviceToolExecutor.execute].
 */
private suspend fun DeviceToolExecutor.prepareGuarded(invoke: ControlMessage.ToolInvoke): ToolPreparation =
    runCatching { prepare(invoke.tool, invoke.arguments) }
        .getOrElse { failure ->
            if (failure is CancellationException || failure !is Exception) throw failure
            ToolPreparation.Rejected(
                ToolOutcome.Failed("execution_failed", failure.message ?: "The tool action failed."),
            )
        }

/**
 * Derive the confirmation request from a prepared invocation: the prompt is the Mac's summary,
 * and the arguments and the spoken read-back come from the resolved arguments and [recipient].
 */
internal fun ControlMessage.ToolInvoke.toConfirmationRequest(recipient: String? = null): ConfirmationRequest {
    val flat = flatArguments(arguments)
    return ConfirmationRequest(
        invocationId = invocationId,
        turnId = turnId,
        tool = tool,
        risk = risk,
        prompt = summary,
        recipient = recipient,
        arguments = flat,
        readBack = SpokenConfirmation.readBack(tool, flat, SpokenConfirmation.spokenRecipient(recipient), summary),
    )
}

/** Each top-level argument as a string: a JSON string's content, anything else as JSON text. */
private fun flatArguments(arguments: JsonElement): Map<String, String> =
    ToolArguments.asObject(arguments)
        ?.filterValues { it !is JsonNull }
        ?.mapValues { (_, value) -> (value as? JsonPrimitive)?.takeIf { it.isString }?.content ?: value.toString() }
        .orEmpty()
