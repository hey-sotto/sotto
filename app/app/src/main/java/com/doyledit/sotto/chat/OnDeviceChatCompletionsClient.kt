// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.llm.GemmaPrompt
import com.doyledit.sotto.llm.OnDeviceLlm
import com.doyledit.sotto.llm.TurnMarkerFilter
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.flow

/**
 * A [ChatCompletionsClient] that can report whether it is able to serve a turn at all.
 *
 * The fallback router needs that answer before it decides to reroute a failed Mac turn,
 * and it must be able to ask without opening a stream.
 */
interface LocalCompletions : ChatCompletionsClient {
    /** Whether a turn can be served right now. */
    fun isReady(): Boolean
}

/**
 * Serves a chat turn from the phone's own model, so sotto still answers with the link down
 * (the design's "off-network, a small on-device model still answers").
 *
 * The emitted sequence is the ordinary one the ViewModel already folds, with one addition:
 * [StreamEvent.ServedLocally] leads the stream so the transcript can say who answered. That
 * marker is synthesized here and never decoded off the wire, because the honest failure of
 * a silent fallback is a local reply that reads as the Mac's.
 *
 * @property llm the runtime that executes the edge model.
 * @property promptBudget the prompt size the conversation is trimmed to fit.
 */
class OnDeviceChatCompletionsClient(
    private val llm: OnDeviceLlm,
    private val promptBudget: Int = GemmaPrompt.DEFAULT_MAX_CHARS,
) : LocalCompletions {
    override fun isReady(): Boolean = llm.isReady()

    // The phone's own model never reaches the Mac, so the turn id, chat binding and think flag are
    // ignored: this model has no thinking channel, and the reply is the same with or without it.
    override fun stream(
        messages: List<ChatMessage>,
        voice: Boolean,
        turnId: String?,
        binding: ChatBinding?,
        think: Boolean,
    ): Flow<StreamEvent> =
        flow {
            if (!llm.isReady()) {
                emit(StreamEvent.Failed(NO_MODEL_MESSAGE, EDGE_MODEL_UNAVAILABLE))
                return@flow
            }
            emit(StreamEvent.ServedLocally)
            emit(StreamEvent.RoleStarted)
            val markers = TurnMarkerFilter()
            llm.generate(GemmaPrompt.render(messages, voice, promptBudget)).collect { fragment ->
                val text = markers.push(fragment)
                if (text.isNotEmpty()) emit(StreamEvent.Delta(text))
            }
            markers.flush().takeIf { it.isNotEmpty() }?.let { emit(StreamEvent.Delta(it)) }
            emit(StreamEvent.Completed(FINISH_REASON))
            emit(StreamEvent.Done)
        }.catch { cause -> emit(StreamEvent.Failed(cause.message ?: GENERATION_FAILED, EDGE_GENERATION_FAILED)) }

    companion object {
        /** The failure code for a phone with no edge bundle installed. */
        const val EDGE_MODEL_UNAVAILABLE = "edge_model_unavailable"

        /** The failure code for an edge turn the runtime could not complete. */
        const val EDGE_GENERATION_FAILED = "edge_generation_failed"

        private const val FINISH_REASON = "stop"
        private const val GENERATION_FAILED = "The on-device model could not finish the reply."
        private const val NO_MODEL_MESSAGE =
            "Your Mac is unreachable and no on-device model is installed, so this turn cannot be answered."
    }
}
