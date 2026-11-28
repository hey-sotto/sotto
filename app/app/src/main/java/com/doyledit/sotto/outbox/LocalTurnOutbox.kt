// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.outbox

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.channels.BufferOverflow
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.consumeEach
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject
import java.util.UUID

/**
 * The queue of phone-handled exchanges that have not reached the Mac yet, and the flusher that
 * reports them to `POST /v1/local-turns` (fast-path design section 2).
 *
 * It is process-wide (see [LocalTurnOutboxes]) and persisted, so a wake overlay session that ends
 * loses nothing. The flusher runs on its own coroutine, oldest record first and one at a time. It
 * never runs ahead of a completion and a completion never waits for it: [enqueue] and [flush]
 * return at once, and the two may be in flight together.
 *
 * What the Mac answers decides what happens to the record:
 *
 * | Answer | Outcome |
 * | --- | --- |
 * | `200`, `201` | Removed; the chat ids it echoes are written into the key's queued records. |
 * | `404` `chat_not_found` / `project_not_found` | Dropped, flushing goes on. |
 * | any other `404`, `405` | Kept; flushing stops until the pairing or the app version changes. |
 * | `422` | Dropped with a warning that carries no text, flushing goes on. |
 * | anything else, or a transport failure | Kept; flushing stops until the next trigger. |
 *
 * Arguments:
 *     store: Where the queue is kept between process lives.
 *     transport: The HTTP seam.
 *     peerId: The NodeId of the paired Mac, or null when unpaired (nothing is sent then).
 *     appVersion: The installed app version, part of the stop stamp.
 *     scope: Owns the flusher coroutine.
 *     io: The dispatcher the store's file work runs on.
 *     log: Where drops and stops are counted.
 *     cap: The most records kept; the oldest are dropped past it.
 */
@Suppress("LongParameterList", "TooManyFunctions") // seams in, and one small step per row of the table
class LocalTurnOutbox(
    private val store: LocalTurnStore,
    private val transport: LocalTurnTransport,
    private val peerId: suspend () -> String?,
    private val appVersion: Int,
    private val scope: CoroutineScope,
    private val io: CoroutineDispatcher,
    private val log: OutboxLog = OutboxLog.None,
    private val cap: Int = MAX_TURNS,
) {
    private val lock = Mutex()
    private var cache: OutboxSnapshot? = null
    private val triggers = Channel<Unit>(Channel.CONFLATED)
    private val echoed =
        MutableSharedFlow<LocalTurnEcho>(
            extraBufferCapacity = ECHO_BUFFER,
            onBufferOverflow = BufferOverflow.DROP_OLDEST,
        )

    /**
     * The chat the Mac named in each `200` or `201` it answered, by conversation key. A
     * conversation still unbound on that key adopts it, so the next completion joins the chat the
     * exchange was filed under instead of making a second one.
     */
    val echoes: SharedFlow<LocalTurnEcho> = echoed.asSharedFlow()

    init {
        scope.launch { triggers.consumeEach { drainContained() } }
    }

    /** A new conversation key. A conversation keeps its key until New chat, another chat or a delete. */
    fun newKey(): String = UUID.randomUUID().toString()

    /**
     * Queue [turn] behind the others, stamped with the paired Mac when it names none (a turn made
     * while unpaired is dropped). The oldest records go when the queue is over its cap. A failed
     * save throws and drops this record (memory and file stay at the previous queue); the caller
     * contains the fault.
     *
     * Arguments:
     *     turn: The exchange and the routing it is sent under.
     */
    suspend fun enqueue(turn: QueuedLocalTurn) {
        lock.withLock {
            val current = snapshot()
            if (current.turns.any { it.record.turnId == turn.record.turnId }) return
            // Stamped with the Mac paired now, so the record can never reach another one. Unpaired
            // (unpair or erase while the action ran), there is no Mac it may go to: it is dropped.
            val peer = turn.peer ?: withContext(io) { peerId() }
            if (peer == null) {
                log.warn("outbox: dropped a record made while unpaired")
                return
            }
            val all = current.turns + turn.copy(peer = peer)
            val over = (all.size - cap).coerceAtLeast(0)
            if (over > 0) log.warn("outbox full: dropped the $over oldest record(s)")
            commit(current.copy(turns = all.drop(over)))
        }
    }

    /**
     * Write a chat the Mac named for conversation [key] into its queued records that name none, so
     * records still waiting follow the chat the Mac created.
     *
     * Arguments:
     *     key: The conversation key.
     *     chatId: The chat the Mac echoed or bound, or null (nothing changes).
     *     projectId: The chat's project, kept where a record already names one.
     */
    suspend fun bind(
        key: String,
        chatId: String?,
        projectId: String?,
    ) {
        if (chatId == null) return
        lock.withLock { bindLocked(key, chatId, projectId) }
    }

    /** Ask the flusher to run. Never waits: the work happens on the outbox's own coroutine. */
    fun flush() {
        triggers.trySend(Unit)
    }

    /** The queued records, oldest first. */
    suspend fun pending(): List<QueuedLocalTurn> = lock.withLock { snapshot().turns }

    /** Empty the queue, its file and the stop state (unpair and erase). A record in flight is not kept. */
    suspend fun clear() {
        lock.withLock {
            cache = OutboxSnapshot()
            withContext(io) { store.clear() }
        }
    }

    /** One drain that a storage or Keystore fault cannot take the flusher down with: the next trigger retries. */
    @Suppress("TooGenericExceptionCaught")
    private suspend fun drainContained() {
        try {
            drain()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (
            @Suppress("SwallowedException") fault: Exception,
        ) {
            log.warn("outbox: a storage fault stopped this flush")
        }
    }

    @Suppress("ReturnCount") // one exit per reason the flusher stops
    private suspend fun drain() {
        val peer = withContext(io) { peerId() } ?: return
        val stamp = "$peer|$appVersion"
        while (true) {
            val head =
                lock.withLock {
                    val current = snapshot()
                    if (current.halted == stamp) return
                    val first = current.turns.firstOrNull() ?: return
                    if (first.peer != peer) {
                        log.warn("outbox: dropped a record made under another pairing")
                        commit(current.copy(turns = current.turns.drop(1)))
                        null
                    } else {
                        first
                    }
                } ?: continue
            val reply = sendOrNull(head) ?: return
            if (!settle(head, reply, stamp)) return
        }
    }

    @Suppress("TooGenericExceptionCaught") // any transport fault keeps the record for the next trigger
    private suspend fun sendOrNull(turn: QueuedLocalTurn): LocalTurnReply? =
        try {
            transport.post(requestFor(turn))
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (
            @Suppress("SwallowedException") fault: Exception,
        ) {
            null
        }

    /** Applies the Mac's answer to [head]; false stops the flusher. */
    @Suppress("ReturnCount") // one early exit per row of the answers table
    private suspend fun settle(
        head: QueuedLocalTurn,
        reply: LocalTurnReply,
        stamp: String,
    ): Boolean =
        lock.withLock {
            val current = snapshot()
            // Cleared (unpair or erase) while the request was on the wire: nothing comes back.
            if (current.turns.none { it.record.turnId == head.record.turnId }) return@withLock false
            val without = current.copy(turns = current.turns.filterNot { it.record.turnId == head.record.turnId })
            when {
                reply.status == HTTP_OK || reply.status == HTTP_CREATED -> {
                    commit(without)
                    val ids = echoedIds(reply.body)
                    bindLocked(head.key, ids.first, ids.second)
                    ids.first?.let { echoed.tryEmit(LocalTurnEcho(head.key, it, ids.second)) }
                    true
                }
                reply.status == HTTP_NOT_FOUND && GONE.containsMatchIn(reply.body) -> {
                    commit(without)
                    true
                }
                reply.status == HTTP_NOT_FOUND || reply.status == HTTP_METHOD_NOT_ALLOWED -> {
                    log.warn("outbox: the Mac has no local-turns route; stopped until the pairing or app changes")
                    commit(current.copy(halted = stamp))
                    false
                }
                reply.status == HTTP_UNPROCESSABLE -> {
                    log.warn("outbox: the Mac refused a record as invalid; dropped it")
                    commit(without)
                    true
                }
                else -> false
            }
        }

    private suspend fun bindLocked(
        key: String,
        chatId: String?,
        projectId: String?,
    ) {
        if (chatId == null) return
        val current = snapshot()
        var changed = false
        val turns =
            current.turns.map {
                if (it.key == key && it.chatId == null) {
                    changed = true
                    it.copy(chatId = chatId, projectId = it.projectId ?: projectId)
                } else {
                    it
                }
            }
        if (changed) commit(current.copy(turns = turns))
    }

    private suspend fun snapshot(): OutboxSnapshot = cache ?: withContext(io) { store.load() }.also { cache = it }

    private suspend fun commit(next: OutboxSnapshot) {
        // Memory follows the file: a failed save leaves both at the previous queue.
        withContext(io) { store.save(next) }
        cache = next
    }

    private fun requestFor(turn: QueuedLocalTurn): LocalTurnRequest {
        val headers = linkedMapOf<String, String>()
        turn.chatId?.takeIf(ROUTING_ID::matches)?.let { headers[CHAT_HEADER] = it }
        turn.projectId?.takeIf(ROUTING_ID::matches)?.let { headers[PROJECT_HEADER] = it }
        if (turn.wake) headers[ORIGIN_HEADER] = WAKE
        val body = OutboxJson.encodeToString(LocalTurnRecord.serializer(), turn.record)
        return LocalTurnRequest(headers, body, turn.peer)
    }

    private fun echoedIds(body: String): Pair<String?, String?> {
        val json: JsonObject =
            runCatching { OutboxJson.parseToJsonElement(body).jsonObject }.getOrNull() ?: return null to null

        fun field(name: String) = (json[name] as? JsonPrimitive)?.contentOrNull?.takeIf(ROUTING_ID::matches)
        return field("chat_id") to field("project_id")
    }

    companion object {
        /** The most records the outbox keeps. */
        const val MAX_TURNS = 200

        private const val ECHO_BUFFER = 16

        private const val CHAT_HEADER = "X-Sotto-Chat-Id"
        private const val PROJECT_HEADER = "X-Sotto-Project-Id"
        private const val ORIGIN_HEADER = "X-Sotto-Origin"
        private const val WAKE = "wake"
        private const val HTTP_OK = 200
        private const val HTTP_CREATED = 201
        private const val HTTP_NOT_FOUND = 404
        private const val HTTP_METHOD_NOT_ALLOWED = 405
        private const val HTTP_UNPROCESSABLE = 422
        private val ROUTING_ID = Regex("^[0-9A-Za-z._:-]{1,128}$")
        private val GONE = Regex("\"code\"\\s*:\\s*\"(chat_not_found|project_not_found)\"")
    }
}
