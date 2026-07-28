// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import kotlinx.coroutines.channels.Channel
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonPrimitive

/**
 * An in-memory [SyncStream] standing in for the Mac. Messages the session sends land in
 * [sent]; [reply] queues what the Mac answers with, and [endOfStream] closes it cleanly.
 * This is the seam that lets the whole `sotto/sync/1` protocol be exercised as `test:ci`
 * with no sidecar, no socket, and no Mac.
 */
class FakeSyncStream(
    override val deviceId: String = "phone-endpoint",
) : SyncStream {
    private val inbound = Channel<JsonObject?>(Channel.UNLIMITED)

    /** Every message the session has written, in order. */
    val sent = mutableListOf<JsonObject>()

    /** True once the session closed the stream. */
    var closed: Boolean = false
        private set

    override suspend fun send(message: JsonObject) {
        sent += message
    }

    override suspend fun receive(): JsonObject? = inbound.receive()

    override fun close() {
        closed = true
    }

    /** Queue one message for the session to read. */
    fun reply(message: JsonObject) {
        inbound.trySend(message)
    }

    /** Queue a clean end of stream, which ends the session's read loop. */
    fun endOfStream() {
        inbound.trySend(null)
    }

    /** The messages of one wire `type`, in order. */
    fun sentOfType(type: String): List<JsonObject> = sent.filter { it["type"]?.jsonPrimitive?.content == type }

    /** The single message of one wire `type`; fails the test if there is not exactly one. */
    fun onlySentOfType(type: String): JsonObject = sentOfType(type).single()
}
