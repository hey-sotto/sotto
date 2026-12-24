// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.fastpath

import com.doyledit.sotto.diagnostics.FastPathStep
import com.doyledit.sotto.tools.ToolOutcome
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.time.LocalTime

/** A phone for the fast path tests: every answer is a field, every call is recorded. */
class FakeFastPathHost : FastPathHost {
    var on = true
    var isPaired = true
    var block: FastPathStep? = null
    var ready = true
    var outcome: ToolOutcome = ToolOutcome.Ok(buildJsonObject { put("started", true) })
    var contacts: Set<String> = emptySet()
    var contactFailure: Exception? = null
    val prepared = mutableListOf<Pair<String, JsonObject>>()
    val executed = mutableListOf<Pair<String, JsonObject>>()
    val blockQueries = mutableListOf<Pair<String, String?>>()
    var earcons = 0
    var contactReads = 0
    var pairedReads = 0
    var hold: kotlinx.coroutines.CompletableDeferred<Unit>? = null

    override fun quickCommandsOn() = on

    override fun playDone() {
        earcons++
    }

    override suspend fun paired(): Boolean {
        pairedReads++
        return isPaired
    }

    override suspend fun contactWords(): Set<String> {
        contactReads++
        contactFailure?.let { throw it }
        return contacts
    }

    override fun now(): LocalTime = LocalTime.of(9, 0)

    override fun toolBlock(
        tool: String,
        projectId: String?,
    ): FastPathStep? {
        blockQueries += tool to projectId
        return block
    }

    override suspend fun prepare(
        tool: String,
        arguments: JsonObject,
    ): Boolean {
        prepared += tool to arguments
        return ready
    }

    override suspend fun execute(
        tool: String,
        arguments: JsonObject,
    ): ToolOutcome {
        executed += tool to arguments
        hold?.await()
        return outcome
    }
}
