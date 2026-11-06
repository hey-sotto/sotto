// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.doyledit.sotto.chat.ConversationIntent
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.getAndUpdate
import kotlinx.coroutines.flow.update

/**
 * Intents another screen leaves for the conversation (open this chat, start a chat in this
 * project, read the projects again), held until the conversation is on screen to apply them.
 * The conversation's ViewModel lives on its own back-stack entry, so a screen pushed on top of
 * it cannot reach it directly; it posts here and pops back, and the conversation drains the
 * queue in order when it composes.
 *
 * One per navigation host (remembered there), never a process-wide singleton.
 */
class ConversationHandoff {
    private val _pending = MutableStateFlow<List<ConversationIntent>>(emptyList())

    /** The intents waiting for the conversation, oldest first. */
    val pending: StateFlow<List<ConversationIntent>> = _pending.asStateFlow()

    /** Leave [intent] for the conversation. */
    fun post(intent: ConversationIntent) {
        _pending.update { it + intent }
    }

    /** Take every waiting intent, oldest first, leaving none. */
    fun drain(): List<ConversationIntent> = _pending.getAndUpdate { emptyList() }
}

/**
 * Apply what another screen left for the conversation (a project screen's "open this chat" or
 * "new chat in this project", or a project change for the drawer), in order, while the
 * conversation is on screen; anything posted while it is away waits until it is back.
 *
 * Arguments:
 *     onIntent: The conversation's intent sink.
 */
@Composable
fun ConversationHandoff.ApplyTo(onIntent: (ConversationIntent) -> Unit) {
    val waiting by pending.collectAsStateWithLifecycle()
    LaunchedEffect(waiting) { drain().forEach(onIntent) }
}
