// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

/**
 * When a voice surface (in-app voice mode or the wake overlay) may confirm a high-risk tool out
 * loud rather than on the card (docs/specs/tools.md section 3.4): only for a turn the owner spoke
 * on this surface and that is still in flight, while the surface is on screen and unmuted, and
 * while the phone is unlocked. A typed turn, a backgrounded app, a muted mic, or a locked phone
 * gets the card and its tray alert instead, and acting on that alert needs an unlock, so a spoken
 * "yes" can never approve a text from a locked phone in someone else's hands.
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

    /** Whether a confirmation may be asked out loud right now. */
    fun allowsSpokenConfirmation(): Boolean {
        val surfaceReady = voiceTurnInFlight && visible && !muted
        return surfaceReady && !isDeviceLocked()
    }
}
