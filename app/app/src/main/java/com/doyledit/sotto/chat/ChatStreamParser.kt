// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive

/**
 * Decodes the Server-Sent Events of a streamed chat completion into [StreamEvent]s.
 *
 * The parser is line-oriented and stateless: feed it each raw SSE line and it yields
 * at most one event. Per docs/specs/api.md section 8.4, any line that is not a
 * `data:` line (comments, heartbeats, blanks) and any `data:` payload that is neither
 * valid chunk JSON nor `[DONE]` is ignored (returns `null`). Callers detect a stream
 * that ends without a [StreamEvent.Done] and treat that turn as failed (section 9.2).
 */
object ChatStreamParser {
    private const val DATA_PREFIX = "data:"
    private const val DONE_SENTINEL = "[DONE]"

    private const val OBJECT_KEY = "object"
    private const val ACTIVITY_OBJECT = "sotto.activity"

    private val json = Json { ignoreUnknownKeys = true }

    /**
     * Decodes a single SSE line.
     *
     * @param line one raw line from the event stream, with or without a trailing newline.
     * @return the decoded [StreamEvent], or `null` for any line the client must ignore.
     */
    fun parseLine(line: String): StreamEvent? {
        val payload = dataPayload(line) ?: return null
        return when {
            payload.isEmpty() -> null
            payload == DONE_SENTINEL -> StreamEvent.Done
            isActivity(payload) -> decodeActivity(payload)
            else -> decodeChunk(payload)
        }
    }

    /**
     * Reads the served model off a single SSE line.
     *
     * @param line one raw line from the event stream, with or without a trailing newline.
     * @return the chunk's non-blank `model`, or `null` for any other line.
     */
    fun servedModel(line: String): String? =
        dataPayload(line)
            ?.takeUnless { it.isEmpty() || it == DONE_SENTINEL || isActivity(it) }
            ?.let(::decode)
            ?.model
            ?.takeIf(String::isNotBlank)

    /** The trimmed payload of a `data:` line, or `null` when [line] is not a `data:` line. */
    private fun dataPayload(line: String): String? {
        val trimmed = line.trimEnd()
        if (!trimmed.startsWith(DATA_PREFIX)) return null
        return trimmed.removePrefix(DATA_PREFIX).trim()
    }

    /**
     * True for an out-of-band `sotto.activity` event.
     *
     * A substring test runs first, so ordinary content lines skip the JSON parse. It relies
     * on the server writing the `object` value as the literal text with no JSON escapes.
     * A delta that quotes the literal text passes the substring test and then fails the
     * full check, so it still decodes as a chunk.
     */
    private fun isActivity(payload: String): Boolean {
        if (!payload.contains(ACTIVITY_OBJECT)) return false
        return runCatching {
            (json.parseToJsonElement(payload) as? JsonObject)
                ?.get(OBJECT_KEY)
                ?.jsonPrimitive
                ?.contentOrNull == ACTIVITY_OBJECT
        }.getOrDefault(false)
    }

    /** Decodes an activity event; a malformed one yields `null` and leaves the stream alive. */
    private fun decodeActivity(payload: String): StreamEvent? =
        runCatching {
            json.decodeFromString(ActivityEventWire.serializer(), payload).item.toActivityItem()
        }.getOrNull()?.let { StreamEvent.Activity(it) }

    private fun decodeChunk(payload: String): StreamEvent? = decode(payload)?.toEvent()

    private fun decode(payload: String): ChatCompletionChunk? =
        runCatching {
            json.decodeFromString(ChatCompletionChunk.serializer(), payload)
        }.getOrNull()

    private fun ChatCompletionChunk.toEvent(): StreamEvent? {
        val choice = choices.firstOrNull()
        val delta = choice?.delta
        return when {
            error != null -> StreamEvent.Failed(error.message, error.code)
            choice == null -> null
            choice.finishReason != null -> StreamEvent.Completed(choice.finishReason)
            delta?.role != null && delta.content.isNullOrEmpty() -> StreamEvent.RoleStarted
            delta?.content != null -> StreamEvent.Delta(delta.content)
            else -> null
        }
    }
}
