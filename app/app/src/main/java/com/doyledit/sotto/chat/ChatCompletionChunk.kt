// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

/**
 * Wire shape of a `chat.completion.chunk` SSE payload (docs/specs/api.md section 8.2).
 *
 * Only the fields the client acts on are modelled; unknown fields (`id`, `object`,
 * `created`, `model`, `usage`) are ignored by the decoder. `choices` is empty on the
 * optional usage-only chunk, and `error` is present only on the mid-stream error
 * envelope (section 9.2).
 */
@Serializable
data class ChatCompletionChunk(
    val choices: List<ChunkChoice> = emptyList(),
    val error: ChunkError? = null,
)

/** A single `choices` element: a delta plus, on the terminal chunk, a finish reason. */
@Serializable
data class ChunkChoice(
    val delta: ChunkDelta = ChunkDelta(),
    @SerialName("finish_reason")
    val finishReason: String? = null,
)

/** The incremental delta: `role` on the first chunk, `content` on content chunks. */
@Serializable
data class ChunkDelta(
    val role: String? = null,
    val content: String? = null,
)

/** The OpenAI error envelope carried inside a failed stream (section 9.1). */
@Serializable
data class ChunkError(
    val message: String = "",
    val code: String? = null,
)
