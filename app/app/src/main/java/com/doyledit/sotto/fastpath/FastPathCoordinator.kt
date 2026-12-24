// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.fastpath

import android.util.Log
import com.doyledit.sotto.diagnostics.DiagnosticsLog
import com.doyledit.sotto.diagnostics.FastPathEvent
import com.doyledit.sotto.diagnostics.FastPathFaultEvent
import com.doyledit.sotto.diagnostics.FastPathFaultStage
import com.doyledit.sotto.diagnostics.FastPathIntent
import com.doyledit.sotto.diagnostics.FastPathOutcome
import com.doyledit.sotto.diagnostics.FastPathStep
import com.doyledit.sotto.tools.ToolOutcome
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import java.util.concurrent.atomic.AtomicBoolean

/** A matched request that passed every precondition and is ready to run. */
class FastPathPlan internal constructor(
    internal val match: FastPathMatch,
    internal val arguments: JsonObject,
    internal val startedAt: Long,
)

/**
 * What the phone says and does for a handled request.
 *
 * Arguments:
 *     text: The reply, always stored in the chat.
 *     speak: Whether the loop speaks [text]. False for a media key that worked, which plays the
 *         host's success sound instead.
 *     ok: Whether the action ran.
 *     tool: What the phone ran and how it ended, for the record the outbox reports to the Mac, or
 *         null for a reply that ran nothing (the time).
 */
data class FastPathReply(
    val text: String,
    val speak: Boolean,
    val ok: Boolean,
    val tool: FastPathToolRun? = null,
)

/**
 * One tool run as the Mac's `POST /v1/local-turns` record states it.
 *
 * Arguments:
 *     name: The tool.
 *     status: `ok`, `error` or `unavailable`, as the executor reported it.
 *     arguments: The arguments it ran with.
 *     errorCode: The executor's error code, or null on success.
 */
data class FastPathToolRun(
    val name: String,
    val status: String,
    val arguments: JsonObject,
    val errorCode: String?,
)

/**
 * Decides whether a spoken final transcript is a phone-handled request, and runs it (design
 * 2026-11-06-fast-path-design.md, section 1 "Running it"). Pure over [FastPathHost].
 *
 * A request that does not match writes nothing. A matched request that fails a precondition
 * declines silently and is logged by intent and step name only. Once [run] is entered the action
 * has been attempted, and the caller never also sends the utterance to the Mac.
 *
 * The matcher and replies are lazies so the production build parses the data file off the main
 * thread (see `FastPathAssets.prewarm`) and the first spoken turn finds it parsed.
 *
 * Arguments:
 *     matcher: The strict whole-sentence matcher.
 *     replies: The reply templates.
 *     host: The phone.
 *     log: The diagnostics log; events carry enums and a duration, never the transcript.
 *     wallClock: Epoch milliseconds, for the event stamp.
 *     monotonic: A monotonic millisecond clock, for the duration.
 *     warn: Receives the one content-free line a fault writes (the stage and the exception class,
 *         once per coordinator); logcat in production.
 */
@Suppress("LongParameterList") // the seams a test replaces: host, log, two clocks, the warning line
class FastPathCoordinator(
    matcher: Lazy<FastPathMatcher>,
    replies: Lazy<FastPathReplies>,
    private val host: FastPathHost,
    private val log: DiagnosticsLog = DiagnosticsLog.None,
    private val wallClock: () -> Long = System::currentTimeMillis,
    private val monotonic: () -> Long = { System.nanoTime() / NANOS_PER_MILLI },
    private val warn: (String) -> Unit = { Log.w(LOG_TAG, it) },
) {
    private val matcher by matcher
    private val replies by replies
    private val warned = AtomicBoolean(false)

    /** A coordinator over a matcher and replies that are already built. */
    @Suppress("LongParameterList")
    constructor(
        matcher: FastPathMatcher,
        replies: FastPathReplies,
        host: FastPathHost,
        log: DiagnosticsLog = DiagnosticsLog.None,
        wallClock: () -> Long = System::currentTimeMillis,
        monotonic: () -> Long = { System.nanoTime() / NANOS_PER_MILLI },
        warn: (String) -> Unit = { Log.w(LOG_TAG, it) },
    ) : this(lazyOf(matcher), lazyOf(replies), host, log, wallClock, monotonic, warn)

    /**
     * Match [raw] and check every precondition, in the design's order.
     *
     * Arguments:
     *     raw: The corrected raw recognizer text of a spoken turn.
     *     scene: The conversation's state.
     *     record: False for a dry check that must not write the log.
     *
     * Returns:
     *     The plan to [run], or null when the request goes to the Mac as an ordinary turn.
     */
    @Suppress("ReturnCount") // guard clauses: each early exit is one precondition
    suspend fun plan(
        raw: String,
        scene: FastPathScene,
        record: Boolean = true,
    ): FastPathPlan? {
        if (!host.quickCommandsOn()) return null
        // Match without the contact book first: it is read (a content-provider query) only for the
        // rare request that already matched, so a turn that goes to the Mac pays nothing for it.
        val now = host.now()
        // A matcher that cannot be built or run means no quick commands, never a failed turn, and
        // never a silent one: the fault is logged and recorded by stage.
        val built = guarded(FastPathFaultStage.MATCHER) { matcher } ?: return null
        val first = guarded(FastPathFaultStage.MATCH) { built.match(raw, emptySet(), now) } ?: return null
        val contacts = guarded(FastPathFaultStage.CONTACTS) { host.contactWords() } ?: return null
        val match =
            if (contacts.isEmpty()) {
                first
            } else {
                // A null inside the list is the contact book vetoing a request that matched without it;
                // a null outside is a fault, already recorded.
                val second =
                    guarded(FastPathFaultStage.CONTACTS) { listOf(built.match(raw, contacts, now)) } ?: return null
                second.single() ?: run {
                    // Name the intent and the step only; never the word or the contact.
                    if (record) record(intentOf(first), FastPathOutcome.DECLINED, FastPathStep.CONTACT, monotonic())
                    return null
                }
            }
        // The replies are built lazily and first read in run(), after the turn has committed to the phone,
        // so a construction fault is caught here, while the Mac can still take the turn.
        guarded(FastPathFaultStage.REPLIES) { replies } ?: return null
        val started = monotonic()
        val arguments = argumentsOf(match)
        val declined = declineStep(match, scene, arguments)
        if (declined != null) {
            if (record) record(intentOf(match), FastPathOutcome.DECLINED, declined, started)
            return null
        }
        return FastPathPlan(match, arguments, started)
    }

    /**
     * Run a plan. The action is attempted once; a failed or unavailable result is answered from the
     * failure template.
     */
    suspend fun run(plan: FastPathPlan): FastPathReply {
        val match = plan.match
        val tool = match.tool
        val intent = intentOf(match)
        val outcome = if (tool == null) null else host.execute(tool, plan.arguments)
        if (outcome != null && outcome !is ToolOutcome.Ok) {
            record(intent, FastPathOutcome.FAILED, null, plan.startedAt)
            val run = tool?.let { toolRun(it, plan.arguments, outcome) }
            return FastPathReply(replies.failure(match.intent), speak = true, ok = false, tool = run)
        }
        val text = successText(match, plan.arguments, outcome as ToolOutcome.Ok?)
        record(intent, FastPathOutcome.HANDLED, null, plan.startedAt)
        val quiet = tool == MEDIA_TOOL
        if (quiet) host.playDone()
        return FastPathReply(text, speak = !quiet, ok = true, tool = tool?.let { toolRun(it, plan.arguments, outcome) })
    }

    private fun toolRun(
        tool: String,
        arguments: JsonObject,
        outcome: ToolOutcome?,
    ): FastPathToolRun =
        when (outcome) {
            is ToolOutcome.Failed -> FastPathToolRun(tool, "error", arguments, outcome.code.take(ERROR_CODE_MAX))
            is ToolOutcome.Unavailable ->
                FastPathToolRun(tool, "unavailable", arguments, outcome.code.take(ERROR_CODE_MAX))
            else -> FastPathToolRun(tool, "ok", arguments, null)
        }

    private suspend fun declineStep(
        match: FastPathMatch,
        scene: FastPathScene,
        arguments: JsonObject,
    ): FastPathStep? {
        val project = scene.projectId
        val tool = match.tool
        return when {
            !host.paired() -> FastPathStep.PAIRED
            scene.streaming || scene.loadingChat -> FastPathStep.BUSY
            project != null && project != scene.defaultProjectId -> FastPathStep.PROJECT
            tool == null -> null
            else ->
                host.toolBlock(tool, project ?: scene.defaultProjectId)
                    ?: FastPathStep.NOT_READY.takeUnless { host.prepare(tool, arguments) }
        }
    }

    private fun successText(
        match: FastPathMatch,
        arguments: JsonObject,
        outcome: ToolOutcome.Ok?,
    ): String {
        if (outcome == null) return replies.time(host.now())
        val tool = requireNotNull(match.tool)
        return replies.forToolResult(tool, arguments, outcome.output)
            ?: replies.forMatch(match)
            ?: replies.failure(match.intent)
    }

    /** [block]'s result, or null after recording a fault; cancellation is never a fault. */
    private suspend fun <T> guarded(
        stage: FastPathFaultStage,
        block: suspend () -> T,
    ): T? =
        try {
            block()
        } catch (e: CancellationException) {
            throw e
        } catch (
            @Suppress("TooGenericExceptionCaught") e: Exception,
        ) {
            fault(stage, e)
            null
        }

    private fun fault(
        stage: FastPathFaultStage,
        cause: Exception,
    ) {
        log.record(FastPathFaultEvent(wallClock(), stage))
        // The class name only: a message can carry the transcript or a contact name.
        if (warned.compareAndSet(false, true)) warn("quick commands fault at $stage: ${cause.javaClass.simpleName}")
    }

    private fun record(
        intent: FastPathIntent,
        outcome: FastPathOutcome,
        step: FastPathStep?,
        started: Long,
    ) = log.record(FastPathEvent(wallClock(), intent, outcome, step, (monotonic() - started).coerceAtLeast(0)))

    private fun argumentsOf(match: FastPathMatch): JsonObject =
        JsonObject(
            match.arguments.mapValues { (_, value) ->
                when (value) {
                    is Boolean -> JsonPrimitive(value)
                    is Number -> JsonPrimitive(value)
                    else -> JsonPrimitive(value.toString())
                }
            },
        )

    private fun intentOf(match: FastPathMatch): FastPathIntent = FastPathIntent.valueOf(match.intent.uppercase())

    private companion object {
        const val LOG_TAG = "SottoFastPath"
        const val MEDIA_TOOL = "media_control"
        const val ERROR_CODE_MAX = 64
        const val NANOS_PER_MILLI = 1_000_000L
    }
}
