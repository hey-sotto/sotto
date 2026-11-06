// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.voice

import com.doyledit.sotto.ui.conversation.ChatAction
import com.doyledit.sotto.ui.conversation.ChatMenu
import com.doyledit.sotto.ui.conversation.ChatMenuItem

/**
 * The menu every voice command's row offers, through the same row and menu the drawer uses:
 * Keep, Pin and Delete. Nothing else applies to a chat that is not in the list yet (moving,
 * sharing or renaming one would be organizing a chat the owner has not kept).
 */
val VOICE_COMMAND_MENU: ChatMenu =
    ChatMenu(items = listOf(ChatMenuItem.Keep, ChatMenuItem.Pin, ChatMenuItem.Delete), moveTargets = emptyList())

/**
 * The Voice commands intent a menu action becomes, or null for an action the voice menu never
 * offers.
 *
 * Arguments:
 *     id: The voice command the action is for.
 *     action: The action picked from its menu (Delete already confirmed by the row).
 *
 * Returns: The intent to send to the [VoiceCommandsViewModel], or null.
 */
fun voiceCommandIntent(
    id: String,
    action: ChatAction,
): VoiceCommandsIntent? =
    when (action) {
        ChatAction.Keep -> VoiceCommandsIntent.Keep(id)
        ChatAction.SetPinned(true) -> VoiceCommandsIntent.Pin(id)
        ChatAction.Delete -> VoiceCommandsIntent.Delete(id)
        else -> null
    }
