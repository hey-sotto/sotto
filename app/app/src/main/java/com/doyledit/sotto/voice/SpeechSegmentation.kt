// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

/**
 * Turns reply text into short, speakable chunks. The voice loop feeds each chunk to Kokoro
 * on its own so the first words are heard after one sentence instead of after the whole
 * reply. This is the single source of truth for how a reply is normalized (markdown and
 * emoji stripped, the brand name respelled) and split, shared by the one-shot [OnDeviceTts]
 * path and the streaming [StreamingSpeechSegmenter].
 */
internal object SpeechChunking {
    private const val CHUNK_SOFT_LIMIT = 60
    private const val BRAND_SPOKEN = "sohtoe"
    private val SENTENCE_BOUNDARY = Regex("(?<=[.!?])\\s+")
    private val CLAUSE_BOUNDARY = Regex("(?<=[,;:])\\s+")
    private val BRAND_NAME = Regex("\\bsotto\\b", RegexOption.IGNORE_CASE)

    /**
     * Normalize a reply into plain speech: respell the brand, drop markdown and emoji, and
     * collapse whitespace so nothing spurious is voiced.
     */
    fun normalize(text: String): String = pronounce(stripMarkdown(text))

    /**
     * Split a normalized reply into short chunks: sentences, and any long sentence broken
     * again at its clause boundaries so no single chunk takes long to synthesize before it
     * can start playing.
     */
    fun splitChunks(text: String): List<String> {
        val out = ArrayList<String>()
        for (sentence in text.split(SENTENCE_BOUNDARY)) {
            val trimmed = sentence.trim()
            if (trimmed.length <= CHUNK_SOFT_LIMIT) {
                if (trimmed.isNotBlank()) out.add(trimmed)
            } else {
                out.addAll(trimmed.split(CLAUSE_BOUNDARY).map { it.trim() }.filter { it.isNotBlank() })
            }
        }
        return out.ifEmpty { listOf(text.trim()).filter { it.isNotBlank() } }
    }

    /**
     * The chunks of [text] that are safe to speak now because a sentence boundary follows
     * them. The piece after the last boundary is the still-growing tail: it is withheld
     * even when it already ends in a period, because more text (a decimal, a continuation)
     * could still arrive and change it. Returns nothing until at least one sentence is
     * closed.
     */
    fun closedChunks(text: String): List<String> {
        val normalized = normalize(text)
        val sentences = if (normalized.isEmpty()) emptyList() else normalized.split(SENTENCE_BOUNDARY)
        if (sentences.size <= 1) return emptyList()
        val closed = sentences.dropLast(1).joinToString(" ")
        return splitChunks(closed)
    }

    /** Respell the brand so espeak says "SOH-toh" instead of spelling it out. */
    private fun pronounce(text: String): String = text.replace(BRAND_NAME, BRAND_SPOKEN)

    /**
     * Strip markdown and emoji so they are not spoken aloud (the model formats replies and
     * adds emoji, and TTS would read "asterisk asterisk" or "smiling face"). Turn links into
     * their text, drop the syntax markers, and remove emoji and pictographs.
     */
    private fun stripMarkdown(text: String): String =
        text
            .replace(Regex("\\[([^\\]]+)]\\([^)]*\\)"), "$1")
            .replace(Regex("[*_`#>]"), " ")
            // Emoji and pictographs: supplementary-plane characters (surrogate pairs) plus the
            // BMP symbol/dingbat/arrow ranges, variation selectors, and the zero-width joiner.
            .replace(Regex("[\\uD800-\\uDBFF][\\uDC00-\\uDFFF]"), "")
            .replace(Regex("[\\u2190-\\u27BF\\u2B00-\\u2BFF\\uFE00-\\uFE0F\\u200D\\u2122\\u2139]"), "")
            .replace(Regex("\\s+"), " ")
            .trim()
}

/**
 * Segments a growing reply into speakable chunks so the first sentence can be spoken while
 * the model is still generating, the design's central latency trick. Feed the accumulated
 * reply text to [accept] each time it grows; it returns only the chunks that are now final
 * (a sentence boundary follows them), never the still-growing tail. Call [flush] once with
 * the complete reply to get the remaining tail.
 *
 * The invariant: the concatenation of every [accept] result plus the final [flush] equals
 * `SpeechChunking.splitChunks(SpeechChunking.normalize(fullReply))`, so streaming produces
 * exactly the same audio segmentation as speaking the finished reply, only sooner.
 */
class StreamingSpeechSegmenter {
    private var emitted = 0

    /** Chunks that just became final in [fullText]; empty while only the tail has grown. */
    fun accept(fullText: String): List<String> {
        val closed = SpeechChunking.closedChunks(fullText)
        val fresh = closed.drop(emitted)
        emitted += fresh.size
        return fresh
    }

    /** The remaining chunks once the reply is complete, including the final sentence. */
    fun flush(fullText: String): List<String> {
        val all = SpeechChunking.splitChunks(SpeechChunking.normalize(fullText))
        val fresh = all.drop(emitted)
        emitted = all.size
        return fresh
    }

    /** Ready the segmenter for a new reply. */
    fun reset() {
        emitted = 0
    }
}
