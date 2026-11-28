// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.fastpath

/**
 * The template language of the data file: `(a | b)` one of, `[x]` optional, `{slot}` a slot.
 *
 * Templates match the whole remainder word for word, with no wildcards. The parser and the walk
 * follow `server/orchestrator/tests/fast_path_reference.py`.
 */
internal sealed interface FastPathNode {
    /** A literal word. */
    data class Lit(val word: String) : FastPathNode

    /** A slot by name. */
    data class Slot(val name: String) : FastPathNode

    /** One of several sequences; optional when [optional] is true. */
    data class Alt(val alts: List<List<FastPathNode>>, val optional: Boolean) : FastPathNode

    companion object {
        private val TOKEN = Regex("""\{[a-z_]+\}|[()\[\]|]|[^\s()\[\]|{}]+""")

        /** The tokens of a template string. */
        fun tokens(template: String): List<String> = TOKEN.findAll(template).map { it.value }.toList()

        /**
         * Parse a template into its node list.
         *
         * Arguments:
         *   template: One template string from the data file.
         */
        fun parse(template: String): List<FastPathNode> {
            val parsed = parseAlts(tokens(template) + ")", Cursor(0), ")")
            require(parsed.size == 1) { "template has a stray bar: $template" }
            return parsed[0]
        }

        /** The literal words of a template, slots and punctuation left out. */
        fun literalWords(template: String): Set<String> {
            val isSyntax = { token: String -> token.startsWith("{") || token in PUNCT }
            return tokens(template).filterNot(isSyntax).toSet()
        }

        private val PUNCT = setOf("(", ")", "[", "]", "|")

        private class Cursor(var i: Int)

        private fun parseAlts(
            tokens: List<String>,
            at: Cursor,
            close: String,
        ): List<List<FastPathNode>> {
            val alts = mutableListOf(mutableListOf<FastPathNode>())
            while (at.i < tokens.size && tokens[at.i] != close) {
                val token = tokens[at.i]
                at.i++
                when {
                    token == "|" -> alts += mutableListOf<FastPathNode>()
                    token == "(" || token == "[" -> {
                        val inner = parseAlts(tokens, at, if (token == "(") ")" else "]")
                        alts.last() += Alt(inner, optional = token == "[")
                    }
                    token.startsWith("{") -> alts.last() += Slot(token.substring(1, token.length - 1))
                    else -> alts.last() += Lit(token)
                }
            }
            at.i++
            return alts
        }
    }
}

/** A slot's parsed value and the words it covered. */
internal data class FastPathSlotValue(val value: Any, val words: List<String>)

/** Walks a parsed template against words, calling [done] for every full or partial completion. */
internal class FastPathWalker(
    private val words: List<String>,
    private val parseSlot: (String, List<String>) -> Any?,
) {
    /**
     * Walk [nodes] from word [i].
     *
     * Arguments:
     *   nodes: The template nodes.
     *   i: The first word to read.
     *   env: The slots bound so far.
     *   done: Called with the end index and slots for each way the nodes match.
     */
    fun walk(
        nodes: List<FastPathNode>,
        i: Int,
        env: Map<String, FastPathSlotValue>,
        done: (Int, Map<String, FastPathSlotValue>) -> Unit,
    ) = step(nodes, 0, i, env, done)

    private fun step(
        nodes: List<FastPathNode>,
        k: Int,
        i: Int,
        env: Map<String, FastPathSlotValue>,
        done: (Int, Map<String, FastPathSlotValue>) -> Unit,
    ) {
        if (k == nodes.size) {
            done(i, env)
            return
        }
        val next = { j: Int, e: Map<String, FastPathSlotValue> -> step(nodes, k + 1, j, e, done) }
        when (val node = nodes[k]) {
            is FastPathNode.Lit -> if (i < words.size && words[i] == node.word) next(i + 1, env)
            is FastPathNode.Alt -> {
                if (node.optional) next(i, env)
                for (alt in node.alts) walk(alt, i, env, next)
            }
            is FastPathNode.Slot ->
                for (j in i + 1..words.size) {
                    val span = words.subList(i, j)
                    val value = parseSlot(node.name, span) ?: continue
                    next(j, env + (node.name to FastPathSlotValue(value, span)))
                }
        }
    }
}
