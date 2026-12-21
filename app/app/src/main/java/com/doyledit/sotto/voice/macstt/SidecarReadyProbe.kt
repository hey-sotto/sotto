// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import com.doyledit.sotto.chat.SidecarHttpExchange
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

/**
 * The production [LinkHealthProbe]: `GET /health/ready` over the tunnel, timed, reading
 * `stt_available` (`server/orchestrator/CLAUDE.md`, STT section). The route is peer-exempt, so it
 * answers whatever the pairing state. The time is one complete small request, the steady-state
 * measure the timeout rule needs; a missing field reads as not available.
 *
 * Arguments:
 *     connector: Opens one duplex connection to the local sidecar per probe.
 *     macPeer: The currently paired Mac, or null when unpaired (the probe then fails).
 *     clock: Monotonic milliseconds.
 */
class SidecarReadyProbe(
    private val connector: SidecarConnector,
    private val macPeer: () -> MacPeer?,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = Json { ignoreUnknownKeys = true },
    private val clock: () -> Long = { System.nanoTime() / NANOS_PER_MILLI },
) : LinkHealthProbe {
    override suspend fun check(): LinkHealth? {
        val peer = macPeer() ?: return null
        val exchange = SidecarHttpExchange(connector, peer, ioDispatcher, json)
        val started = clock()
        return try {
            val response = exchange.send("GET", READY_PATH, null)
            val elapsed = clock() - started
            if (response.answered) LinkHealth(elapsed, sttAvailable(response.body)) else null
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (
            @Suppress("TooGenericExceptionCaught", "SwallowedException") failure: Exception,
        ) {
            null
        }
    }

    private fun sttAvailable(body: String): Boolean =
        runCatching {
            json.parseToJsonElement(body).jsonObject["stt_available"]?.jsonPrimitive?.booleanOrNull
        }.getOrNull() == true

    private companion object {
        const val READY_PATH = "/health/ready"
        const val NANOS_PER_MILLI = 1_000_000L
    }
}
