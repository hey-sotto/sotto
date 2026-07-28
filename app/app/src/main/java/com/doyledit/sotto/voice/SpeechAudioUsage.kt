// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import android.media.AudioAttributes

/**
 * The [AudioAttributes] usage a spoken reply is played with (issue #289).
 *
 * `USAGE_ASSISTANT` is the honest description of what Sotto's replies are, and it is what makes
 * the platform treat them as assistant speech (ducking media, following the assistant's routing
 * rules). But the mixer mutes assistant-usage audio for an app that is not the phone's
 * registered assistant, which is why replies were pinned to `USAGE_MEDIA`: media routes to the
 * active output and is always audible. So the usage follows the role rather than being pinned
 * either way.
 *
 * Arguments:
 *     holdsAssistantRole: Whether this app is the phone's assistant right now
 *         ([com.doyledit.sotto.assist.AssistantRoleController.holdsRole]).
 */
fun speechAudioUsage(holdsAssistantRole: Boolean): Int =
    if (holdsAssistantRole) AudioAttributes.USAGE_ASSISTANT else AudioAttributes.USAGE_MEDIA
