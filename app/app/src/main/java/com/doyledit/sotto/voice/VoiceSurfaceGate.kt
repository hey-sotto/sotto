// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import java.util.concurrent.ConcurrentHashMap

/**
 * When a voice surface (in-app voice mode or the wake overlay) may confirm a high-risk tool out
 * loud rather than on the card (docs/specs/tools.md section 3.4): only for a request whose turn
 * this surface can prove it started by voice ([recordVoiceTurn]) and that is still in flight,
 * while the surface is on screen and unmuted, and while the phone is unlocked. A typed turn (or
 * any turn the surface cannot prove it started), a backgrounded app, a muted mic, or a locked
 * phone gets the card and its tray alert instead, and acting on that alert needs an unlock, so a
 * spoken "yes" can never approve a text from a locked phone in someone else's hands.
 *
 * The voice loop writes the fields from the main thread; the tool loop reads them from its own,
 * hence volatile.
 *
 * Arguments:
 *     isDeviceLocked: Whether the phone is locked right now (KeyguardManager.isDeviceLocked).
 */
class VoiceSurfaceGate(
    val isDeviceLocked: () -> Boolean,
) {
    /** The surface sent the current turn by voice and its reply has not finished. */
    @Volatile var voiceTurnInFlight: Boolean = false

    /** The surface is on screen (its lifecycle is at least STARTED). */
    @Volatile var visible: Boolean = false

    /** The owner muted the surface's mic. */
    @Volatile var muted: Boolean = false

    // The Mac turn ids this surface can prove it started by voice.
    private val voiceTurnIds: MutableSet<String> = ConcurrentHashMap.newKeySet()

    /**
     * Record that this surface started the Mac turn [turnId] by voice, so a confirmation that
     * carries it may be asked out loud.
     *
     * Nothing calls this yet: the phone does not learn the Mac's turn id for its own send (the
     * orchestrator stamps each `tool.invoke` with a fresh id, and the completion stream carries
     * none), so every request goes to the card until the phone can mint the turn id the Mac then
     * stamps on its invocations.
     *
     * Arguments:
     *     turnId: The `turn_id` the Mac will stamp on that turn's `tool.invoke` frames.
     */
    fun recordVoiceTurn(turnId: String) {
        voiceTurnIds += turnId
    }

    /**
     * Whether a confirmation for [turnId] may be asked out loud right now: only for a turn this
     * surface started by voice and is still running, on screen, unmuted, with the phone unlocked.
     *
     * Arguments:
     *     turnId: The request's `turn_id`.
     */
    fun allowsSpokenConfirmation(turnId: String): Boolean {
        val surfaceReady = voiceTurnInFlight && visible && !muted
        return surfaceReady && turnId in voiceTurnIds && !isDeviceLocked()
    }
}
