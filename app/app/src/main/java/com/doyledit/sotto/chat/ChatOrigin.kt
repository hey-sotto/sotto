// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

/**
 * Which surface a conversation's turns come from (docs/specs/api.md 7.8). Only the wake-word
 * overlay says so: its turns carry `X-Sotto-Origin: wake`, so a chat it starts stays out of the
 * chat list until it is kept. The app (typed turns and in-app voice mode alike) sends no header.
 *
 * It is a constructor value, threaded from the ViewModel factory down to the transport, never a
 * global, so one overlay session can never mark the in-app conversation's turns.
 *
 * @property header the `X-Sotto-Origin` value, or null to send none.
 */
enum class ChatOrigin(val header: String?) {
    /** The app: a typed turn or in-app voice mode. */
    APP(null),

    /** The "Hey Sotto" overlay (which the assist gesture also lands in). */
    WAKE("wake"),
}
