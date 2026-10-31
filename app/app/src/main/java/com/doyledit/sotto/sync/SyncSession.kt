// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import android.util.Log
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.add
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

/** A sync session that ended on a protocol fault; the engine reconnects from it. */
class SyncProtocolException(message: String) : Exception(message)

/**
 * Told what a [SyncSession] takes in from the Mac, so a store that lives outside the mirror
 * (the Tools-screen toggles) can follow it. Both hooks run on the session's reader, after the
 * mirror has applied the change, and a hook that throws is logged and ignored: the
 * replication already succeeded, and a listener's own failure must not cost the link.
 */
interface SyncSessionListener {
    /**
     * One record the mirror just applied from the Mac: a pulled or live `batch` change, a
     * full-resync record, or the winner of a `stale` push. Whether it won LWW in the mirror
     * is for the listener to check; a record that lost to a local edit is still reported.
     *
     * Arguments:
     *     change: The record as the Mac sent it.
     */
    suspend fun onRemote(change: SyncChange) {}

    /**
     * The session's initial drain has finished (sync.md section 10 step 4). Runs once per
     * session, before the first push is read from the mirror, so a record the listener
     * writes into the outbox here rides that push.
     */
    suspend fun afterDrain() {}

    companion object {
        /** A listener that ignores everything. */
        val NONE: SyncSessionListener = object : SyncSessionListener {}
    }
}

/**
 * One `sotto/sync/1` session with the Mac, from `hello` to the end of the stream
 * (docs/specs/sync.md section 10).
 *
 * The shape is the spec's, in order: greet with the durable cursor and epoch, drain `pull`
 * pages until one comes back with `has_more = false`, then push everything the mirror holds
 * dirty and stay attached, applying live `batch` messages and pushing as the user writes.
 * A `full_resync` reply buffers the whole replacement pull and swaps it in only once it has
 * drained (section 5.2), so an interrupted resync leaves the old mirror rather than an empty
 * one.
 *
 * The session never assigns a `seq` and never invents an id; it is a pure reconciler over
 * [SyncMirror]. It also stamps this phone's `device_id` onto every outgoing record, because
 * a local write is authored before the sidecar is asked for the endpoint id (section 4).
 *
 * Arguments:
 *     stream: The open message stream, which also carries this phone's endpoint id.
 *     mirror: The local mirror to reconcile.
 *     outbox: The local write path whose signals wake the pusher.
 *     pullLimit: The advisory page size asked for on each `pull` (section 5.3).
 *     pingIntervalMillis: How often an idle stream is pinged (section 5.7 recommends 20 s).
 *     now: The millisecond clock stamped into `ping`.
 *     listener: Told each record applied from the Mac and the end of the initial drain.
 *     helloAckTimeoutMillis: How long to wait for `hello_ack` before closing the stream and
 *         failing the session, so the engine redials.
 */
@Suppress("LongParameterList") // seam-injection point; 5 of 8 params are defaulted
class SyncSession(
    private val stream: SyncStream,
    private val mirror: SyncMirror,
    private val outbox: SyncOutbox,
    private val pullLimit: Int = DEFAULT_PULL_LIMIT,
    private val pingIntervalMillis: Long = DEFAULT_PING_INTERVAL_MILLIS,
    private val now: () -> Long = System::currentTimeMillis,
    private val listener: SyncSessionListener = SyncSessionListener.NONE,
    private val helloAckTimeoutMillis: Long = DEFAULT_HELLO_ACK_TIMEOUT_MILLIS,
) {
    private val drained = CompletableDeferred<Unit>()

    // One signal per answered push, so the pusher sends the next chunk only after the last
    // one was answered.
    private val acks = Channel<Unit>(Channel.UNLIMITED)

    // The push awaiting its push_ack, by record id, or null when none is. Set by the pusher
    // and taken by the reader, so it is shared across two coroutines. The wire carries no
    // request id and the pusher keeps one push in flight, so the first push_ack after a push
    // answers it; one that arrives with nothing in flight is a duplicate or unsolicited, and
    // is ignored rather than releasing a second push or resolving records it never named.
    private val inFlight = AtomicReference<Map<String, SyncChange>?>(null)
    private val resyncBuffer = mutableListOf<SyncChange>()
    private var resyncing = false
    private var epoch: String? = null

    @Volatile
    private var unansweredPings = 0

    /**
     * Run the session until the peer closes the stream or a protocol fault ends it.
     * Suspends for the life of one connection; the caller owns the stream and closes it.
     */
    suspend fun run() =
        coroutineScope {
            handshake()
            val pusher = launch { pushLoop() }
            val pinger = launch { pingLoop() }
            try {
                readLoop()
            } finally {
                pusher.cancel()
                pinger.cancel()
            }
        }

    /** Greet the Mac and start the drain (sections 5.1, 5.2 and 10 steps 2 to 4). */
    private suspend fun handshake() {
        val cursor = mirror.cursor()
        val known = mirror.epoch()
        stream.send(
            buildJsonObject {
                put("type", HELLO)
                put("protocol_version", SYNC_PROTOCOL_VERSION)
                put("device_id", stream.deviceId)
                put("cursor", cursor)
                put("epoch", known)
            },
        )
        // The keepalive only starts after the handshake, so without this bound a Mac that admits
        // the stream and never answers (a sidecar newer than the orchestrator, an acceptor paused
        // by a panic lock, a half-open link) would park the session for good and the engine
        // would never redial (section 5.2).
        val ack =
            stream.receiveWithin(helloAckTimeoutMillis, "hello_ack")
                ?: throw SyncProtocolException("the Mac closed before hello_ack")
        if (ack["type"]?.jsonPrimitive?.content != HELLO_ACK) {
            throw SyncProtocolException("the Mac answered hello with ${ack["type"]}")
        }
        val version = ack["protocol_version"]?.jsonPrimitive?.longOrNull ?: SYNC_PROTOCOL_VERSION.toLong()
        if (version > SYNC_PROTOCOL_VERSION) {
            // Only the integer in the ALPN can make a breaking wire change (section 2), so a
            // Mac claiming a higher version is speaking a dialect this build cannot read.
            // Say so before dropping the stream rather than misparsing its batches (5.8).
            fail("protocol_version", "this phone speaks protocol_version $SYNC_PROTOCOL_VERSION")
        }
        epoch = ack["epoch"]?.jsonPrimitive?.contentOrNull
        resyncing = ack["full_resync"]?.jsonPrimitive?.booleanOrNull == true
        if (!resyncing) mirror.rememberEpoch(epoch)
        stream.send(pull(since = if (resyncing) 0L else cursor))
    }

    /** Dispatch inbound messages until the stream ends cleanly (section 5). */
    private suspend fun readLoop() {
        while (true) {
            val message = stream.receive() ?: return
            when (message["type"]?.jsonPrimitive?.content) {
                BATCH -> onBatch(message)
                PUSH_ACK -> onPushAck(message)
                PING -> stream.send(pong(message["t"]?.jsonPrimitive?.longOrNull))
                PONG -> unansweredPings = 0
                ERROR -> throw SyncProtocolException(message["code"]?.jsonPrimitive?.content ?: "unspecified")
                // An additive message type from a newer Mac must not tear the link down.
                else -> continue
            }
        }
    }

    /** Apply one `batch`, then either pull the next page or start pushing (section 5.4). */
    private suspend fun onBatch(message: JsonObject) {
        val changes =
            message["changes"]?.jsonArray.orEmpty().mapNotNull { SyncChange.fromWire(it.jsonObject) }
        val nextCursor = message["next_cursor"]?.jsonPrimitive?.longOrNull ?: mirror.cursor()
        val hasMore = message["has_more"]?.jsonPrimitive?.booleanOrNull == true

        if (resyncing) {
            resyncBuffer += changes
            if (hasMore) return stream.send(pull(since = nextCursor))
            val replacement = resyncBuffer.toList()
            mirror.replaceAll(replacement, nextCursor, epoch)
            resyncBuffer.clear()
            resyncing = false
            replacement.forEach { change -> tell { listener.onRemote(change) } }
        } else {
            mirror.applyBatch(changes, nextCursor)
            changes.forEach { change -> tell { listener.onRemote(change) } }
            if (hasMore) return stream.send(pull(since = nextCursor))
        }
        // The first time through, the drain is done: let the listener seed the outbox before
        // the pusher is released, so its writes go out in the first push. Later live batches
        // just re-complete.
        if (!drained.isCompleted) tell { listener.afterDrain() }
        drained.complete(Unit)
    }

    /** Resolve one `push_ack`: clear, overwrite, or dead-letter per result (section 5.6). */
    private suspend fun onPushAck(message: JsonObject) {
        val answered = inFlight.getAndSet(null) ?: return
        message["results"]?.jsonArray.orEmpty().map { it.jsonObject }.forEach { result ->
            val id = result["id"]?.jsonPrimitive?.content ?: return@forEach
            val pushed = answered[id] ?: return@forEach
            when (result["status"]?.jsonPrimitive?.content) {
                "applied" -> result["seq"]?.jsonPrimitive?.longOrNull?.let { mirror.markApplied(pushed, it) }
                "stale" ->
                    result["winner"]?.jsonObject?.let(SyncChange::fromWire)?.let { winner ->
                        mirror.overwrite(winner)
                        tell { listener.onRemote(winner) }
                    }
                "rejected" ->
                    mirror.deadLetter(pushed, result["reason"]?.jsonPrimitive?.content ?: "rejected by the Mac")
                else -> Unit
            }
        }
        acks.trySend(Unit)
    }

    /**
     * Push dirty records once the drain finishes, then on every local write (step 5). A push
     * carries at most [MAX_PUSH_CHANGES] records, because the Mac refuses a larger one
     * (sync.md section 5.5); the next chunk goes out only after the previous `push_ack`, when
     * the acknowledged records are no longer dirty.
     *
     * A record an answered push left dirty and unchanged (a `stale` with no winner, an
     * `applied` with no seq, a status this build does not know, or no result at all) is not
     * pushed again on its own: re-reading the mirror after every ack would otherwise resend
     * it at link speed for as long as the session lives. It rides along with the next push a
     * local write causes, and every new session tries it afresh.
     */
    private suspend fun pushLoop() {
        drained.await()
        // What the answered pushes left unresolved, by id, as it was pushed.
        val unresolved = mutableMapOf<String, SyncChange>()
        while (true) {
            outbox.drainSignals()
            // Stamp this phone's endpoint id: a local write is authored before the sidecar
            // is asked who we are, and the Mac requires a non-empty writer.
            val pending = mirror.pending().map { it.copy(updatedBy = it.updatedBy.ifBlank { stream.deviceId }) }
            val byId = pending.associateBy { it.id }
            // A record that was resolved, or edited since it was pushed, is no longer a repeat.
            unresolved.entries.retainAll { (id, pushed) -> byId[id]?.isSameEditAs(pushed) == true }
            val (repeats, fresh) = pending.partition { it.id in unresolved }
            if (fresh.isEmpty()) {
                outbox.awaitWrite()
                continue
            }
            // New records first, so a full set of repeats can never crowd them out.
            val chunk = (fresh + repeats).take(MAX_PUSH_CHANGES)
            inFlight.set(chunk.associateBy { it.id })
            stream.send(
                buildJsonObject {
                    put("type", PUSH)
                    putJsonArray("changes") { chunk.forEach { add(it.toWire()) } }
                },
            )
            // Read the mirror again only once this push is answered: by then its records
            // are clean, so the next read holds the next chunk and any write made meanwhile.
            acks.receive()
            chunk.forEach { unresolved[it.id] = it }
        }
    }

    /**
     * Keep an idle stream alive, and notice a dead one: two consecutive unanswered pings
     * mean the link is gone even though the socket has not reported it (section 5.7).
     */
    private suspend fun pingLoop() {
        while (true) {
            delay(pingIntervalMillis)
            if (unansweredPings >= MISSED_PONG_LIMIT) {
                // Close before throwing. The reader is parked in a blocking socket read that
                // coroutine cancellation cannot interrupt, so without this the session would
                // hang on a link that is already gone, which is the one case the keepalive
                // exists to catch. Closing the stream makes that read fail and unwind.
                runCatching { stream.close() }
                throw SyncProtocolException("the Mac missed $MISSED_PONG_LIMIT pongs")
            }
            stream.send(
                buildJsonObject {
                    put("type", PING)
                    put("t", now())
                },
            )
            unansweredPings += 1
        }
    }

    private fun pull(since: Long): JsonObject =
        buildJsonObject {
            put("type", PULL)
            put("since", since)
            put("limit", pullLimit)
        }

    private fun pong(t: Long?): JsonObject =
        buildJsonObject {
            put("type", PONG)
            put("t", t)
        }

    /** Tell the peer why the session is ending (section 5.8), then end it. */
    private suspend fun fail(
        code: String,
        detail: String,
    ): Nothing {
        runCatching {
            stream.send(
                buildJsonObject {
                    put("type", ERROR)
                    put("code", code)
                    put("message", detail)
                },
            )
        }
        throw SyncProtocolException(detail)
    }

    companion object {
        /** The advisory page size for a `pull`; the Mac caps it at 1000 (section 5.3). */
        const val DEFAULT_PULL_LIMIT: Int = 500

        /** The most records one `push` carries; the Mac refuses more than 1000 (section 5.5). */
        const val MAX_PUSH_CHANGES: Int = 500

        /** The idle keepalive interval the spec recommends: 20 s (section 5.7). */
        const val DEFAULT_PING_INTERVAL_MILLIS: Long = 20_000L

        /** How long the phone waits for `hello_ack` before it gives up and redials: 10 s. */
        const val DEFAULT_HELLO_ACK_TIMEOUT_MILLIS: Long = 10_000L

        private const val MISSED_PONG_LIMIT = 2
        private const val HELLO = "hello"
        private const val HELLO_ACK = "hello_ack"
        private const val PULL = "pull"
        private const val BATCH = "batch"
        private const val PUSH = "push"
        private const val PUSH_ACK = "push_ack"
        private const val PING = "ping"
        private const val PONG = "pong"
        private const val ERROR = "error"
    }
}

private const val TAG = "SyncSession"

/**
 * Receive one message, bounded by [timeoutMillis]. On expiry the stream is closed, because the
 * production read is a blocking socket read that cancellation cannot interrupt (the same reason
 * the keepalive closes), and [SyncProtocolException] is thrown so the engine backs off and dials
 * again. The timeout covers a read that does honor cancellation; the close covers one that does
 * not.
 *
 * Arguments:
 *     timeoutMillis: How long to wait.
 *     awaited: The message being waited for, for the failure's text.
 *
 * Returns:
 *     The message, or null when the peer ended the stream cleanly in time.
 */
@Suppress("TooGenericExceptionCaught") // a read failed by our own close is the timeout
private suspend fun SyncStream.receiveWithin(
    timeoutMillis: Long,
    awaited: String,
): JsonObject? =
    coroutineScope {
        val expired = AtomicBoolean(false)
        val deadline =
            launch {
                delay(timeoutMillis)
                expired.set(true)
                runCatching { close() }
            }
        var message: JsonObject? = null
        val answered =
            try {
                withTimeoutOrNull(timeoutMillis) {
                    message = receive()
                    true
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (failure: Exception) {
                if (!expired.get()) throw failure
                null
            } finally {
                deadline.cancel()
            }
        if (answered == null || expired.get()) {
            runCatching { close() }
            throw SyncProtocolException("the Mac did not send $awaited within $timeoutMillis ms")
        }
        message
    }

/** Run one listener hook; its failure is logged and never ends the session. */
private suspend fun tell(hook: suspend () -> Unit) {
    runCatching { hook() }.exceptionOrNull()?.let { failure ->
        if (failure is CancellationException || failure !is Exception) throw failure
        // android.util.Log is absent on a plain JVM; never let logging fail the session.
        runCatching { Log.w(TAG, "a sync listener failed; the session continues", failure) }
    }
}
