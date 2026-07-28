// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.llm

import com.doyledit.sotto.chat.ChatMessage
import com.doyledit.sotto.chat.Role

/**
 * Renders a conversation into the Gemma turn template for the on-device edge model.
 *
 * Off-network there is no orchestrator to assemble the prompt (docs/specs/agent-loop.md
 * section 5: the `edge` tier "runs on the phone, not the Mac", and the orchestrator MUST
 * NOT serve it), so the phone does that job itself. Gemma has no `system` role, so the
 * persona rides the first user turn, which is the template's documented shape.
 *
 * The rendered prompt ends with an open `<start_of_turn>model` so the runtime generates
 * the reply. Older turns are dropped oldest-first to fit [DEFAULT_MAX_CHARS], because E4B
 * carries a far smaller context than the Mac tiers and a blown context fails the turn
 * outright. The newest user turn is never trimmed: half a question is a different question.
 */
object GemmaPrompt {
    /** The persona for a typed turn, which renders as Markdown in the transcript. */
    const val TEXT_PREAMBLE: String =
        "You are Sotto, the user's private assistant. The link to their Mac is down, so you are " +
            "answering on this phone from a small local model. Answer briefly and say plainly when " +
            "you do not know something or would need the Mac to answer it."

    /** The persona for a spoken turn: plain speech only, so nothing pollutes the audio. */
    const val VOICE_PREAMBLE: String =
        "You are Sotto, the user's private assistant. The link to their Mac is down, so you are " +
            "answering on this phone from a small local model. Reply in one or two plain spoken " +
            "sentences with no Markdown, no lists, and no formatting. Say plainly when you do not know."

    /**
     * The default prompt budget in characters. Read it together with the runtime's
     * combined prompt-plus-reply token cap (`MediaPipeOnDeviceLlm.MAX_TOKENS`): 6000
     * characters is about 3000 tokens even at a pessimistic two characters per token, so
     * the reply still has room. Changing either budget means checking the other.
     */
    const val DEFAULT_MAX_CHARS: Int = 6000

    private const val START = "<start_of_turn>"
    private const val END = "<end_of_turn>"
    private val MARKERS = listOf(END, START, "<eos>", "<bos>")

    /** The length of the longest marker, which bounds how much [TurnMarkerFilter] holds. */
    val LONGEST_MARKER: Int = MARKERS.maxOf { it.length }

    /**
     * Whether [text] could be the beginning of a marker, so a fragment ending in it must be
     * held back until the next fragment settles the question.
     *
     * @param text a candidate suffix of generated text.
     * @return true when some marker starts with it.
     */
    fun startsAMarker(text: String): Boolean = MARKERS.any { it.startsWith(text) }

    /**
     * Render [messages] as a Gemma prompt whose final turn is an open model turn.
     *
     * @param messages The conversation so far, oldest first, ending with the new user turn.
     * @param voice True when the reply will be spoken, which selects [VOICE_PREAMBLE].
     * @param maxChars The prompt budget; older turns are dropped until the render fits.
     * @return the prompt text to hand the on-device runtime.
     */
    fun render(
        messages: List<ChatMessage>,
        voice: Boolean = false,
        maxChars: Int = DEFAULT_MAX_CHARS,
    ): String {
        val preamble = if (voice) VOICE_PREAMBLE else TEXT_PREAMBLE
        var start = 0
        while (start < messages.lastIndex && renderFrom(messages, start, preamble).length > maxChars) {
            // Drop whole exchanges, not single messages: a window that opens on a model turn
            // is off-template for Gemma, whose instruction tuning assumes the conversation
            // starts with the user.
            start = nextUserTurn(messages, start + 1)
        }
        return renderFrom(messages, start, preamble)
    }

    /** The first index at or after [from] holding a user turn, or [from] if there is none. */
    private fun nextUserTurn(
        messages: List<ChatMessage>,
        from: Int,
    ): Int {
        for (index in from..messages.lastIndex) {
            if (messages[index].role == Role.User) return index
        }
        return from
    }

    /**
     * Strip any turn or end-of-sequence marker the runtime leaked into generated text, so a
     * template artifact never reaches the transcript or the speech synthesizer.
     *
     * @param text One generated fragment.
     * @return the fragment with template markers removed.
     */
    fun stripTurnMarkers(text: String): String = MARKERS.fold(text) { acc, marker -> acc.replace(marker, "") }

    /** Render the conversation from [start] onward, folding [preamble] into the first turn. */
    private fun renderFrom(
        messages: List<ChatMessage>,
        start: Int,
        preamble: String,
    ): String =
        buildString {
            var first = true
            for (index in start..messages.lastIndex) {
                val message = messages[index]
                val body =
                    if (first && message.role == Role.User) {
                        first = false
                        "$preamble\n\n${message.content}"
                    } else {
                        message.content
                    }
                append(START).append(turnName(message.role)).append('\n')
                append(body).append(END).append('\n')
            }
            append(START).append("model").append('\n')
        }

    /** Gemma names the assistant turn `model`, not `assistant`. */
    private fun turnName(role: Role): String =
        when (role) {
            Role.User -> "user"
            Role.Assistant -> "model"
        }
}
