// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.fastpath

import com.doyledit.sotto.diagnostics.FastPathStep
import com.doyledit.sotto.tools.ToolOutcome
import kotlinx.serialization.json.JsonObject
import java.time.LocalTime

/**
 * What the fast path needs from the phone, behind one seam so the decision logic stays free of
 * Android types. The production implementation is `PhoneFastPathHost`; tests use a fake.
 */
interface FastPathHost {
    /** The Settings toggle "Quick commands on this phone". Off turns the matcher off. */
    fun quickCommandsOn(): Boolean

    /** Whether the phone is paired with a Mac (the fast path never runs on an unpaired phone). */
    suspend fun paired(): Boolean

    /** The words of every contact name in the book, already normalized; empty without READ_CONTACTS. */
    suspend fun contactWords(): Set<String>

    /** The phone's wall clock, for the time reply and for an alarm with no AM or PM. */
    fun now(): LocalTime

    /**
     * The first reason [tool] may not run here without the Mac, or null when it may. [projectId] is
     * the conversation's resolved project (its own, else the default project), whose synced
     * `tool_toggle` rows count with the global ones.
     */
    fun toolBlock(
        tool: String,
        projectId: String?,
    ): FastPathStep?

    /** Whether the executor accepts [arguments] for [tool] (its `prepare` returned Ready). */
    suspend fun prepare(
        tool: String,
        arguments: JsonObject,
    ): Boolean

    /** The short success sound a media key plays instead of speech. Must not block. */
    fun playDone()

    /** Runs [tool] through the same guarded path a Mac `tool.invoke` uses. Called at most once per request. */
    suspend fun execute(
        tool: String,
        arguments: JsonObject,
    ): ToolOutcome
}

/**
 * The conversation's state the preconditions read.
 *
 * Arguments:
 *     streaming: A turn is streaming now.
 *     loadingChat: An opened chat is still loading.
 *     projectId: The project the conversation's binding names, or null when it names none.
 *     defaultProjectId: The default project's id, or null while the project list is unknown.
 */
data class FastPathScene(
    val streaming: Boolean,
    val loadingChat: Boolean,
    val projectId: String?,
    val defaultProjectId: String?,
)
