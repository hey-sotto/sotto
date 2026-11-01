// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import java.util.UUID
import java.util.concurrent.ConcurrentHashMap

/**
 * The record/forget handle a voice surface's send path uses for its own spoken turns, without
 * reaching the rest of the gate.
 */
interface VoiceTurnRecorder {
    /**
     * A spoken turn with this id is about to be sent; confirmations that carry it may be asked
     * out loud.
     *
     * Arguments:
     *     turnId: The id sent as `X-Sotto-Turn-Id`, which the Mac stamps on the turn's invocations.
     */
    fun record(turnId: String)

    /**
     * The spoken turn with this id ended (its reply completed or failed, it was barged in on, the
     * mode switched, or the surface went away); its confirmations go to the card from now on.
     *
     * Arguments:
     *     turnId: An id passed to [record].
     */
    fun forget(turnId: String)
}

/**
 * When a voice surface (in-app voice mode or the wake overlay) may confirm a high-risk tool out
 * loud rather than on the card (docs/specs/tools.md section 3.4): only for a request whose
 * `turn_id` is one this surface minted for its own spoken send and whose turn is still running
 * (recorded until the turn ends), while the surface is on screen and unmuted, and while the phone
 * is unlocked. A typed turn (which carries no id), a turn another surface sent, a finished turn,
 * a backgrounded app, a muted mic, or a locked phone gets the card and its tray alert instead,
 * and acting on that alert needs an unlock, so a spoken "yes" can never approve a text from a
 * locked phone in someone else's hands. A Mac that does not honor `X-Sotto-Turn-Id` stamps its
 * own ids, which never match, so its requests keep going to the card.
 *
 * The voice loop writes from the main thread; the tool loop reads from its own, hence volatile
 * fields and a concurrent id set.
 *
 * Arguments:
 *     isDeviceLocked: Whether the phone is locked right now (KeyguardManager.isDeviceLocked).
 */
class VoiceSurfaceGate(
    val isDeviceLocked: () -> Boolean,
) : VoiceTurnRecorder {
    /** The surface is on screen (its lifecycle is at least STARTED). */
    @Volatile var visible: Boolean = false

    /** The owner muted the surface's mic. */
    @Volatile var muted: Boolean = false

    // The turn ids of this surface's spoken turns that are still running.
    private val voiceTurnIds: MutableSet<String> = ConcurrentHashMap.newKeySet()

    override fun record(turnId: String) {
        voiceTurnIds += turnId
    }

    override fun forget(turnId: String) {
        voiceTurnIds -= turnId
    }

    /**
     * Whether a confirmation for [turnId] may be asked out loud right now.
     *
     * Arguments:
     *     turnId: The request's `turn_id`, as the Mac sent it on the `tool.invoke`.
     */
    fun allowsSpokenConfirmation(turnId: String): Boolean {
        val surfaceReady = visible && !muted && turnId in voiceTurnIds
        return surfaceReady && !isDeviceLocked()
    }
}

/** A fresh turn id for a spoken send: a lowercase hyphenated UUID, inside the Mac's format. */
fun newVoiceTurnId(): String = UUID.randomUUID().toString()

/**
 * The voice loop's current spoken turn: [begin] mints and records an id for a send (dropping the
 * previous turn's, if it never ended), and [end] drops it when the turn ends.
 *
 * Arguments:
 *     recorder: The surface's record/forget handle.
 *     mint: Mints a turn id; [newVoiceTurnId] by default.
 */
class VoiceTurnTracker(
    private val recorder: VoiceTurnRecorder,
    private val mint: () -> String = ::newVoiceTurnId,
) {
    private var current: String? = null

    /**
     * Start a spoken turn, recording its id before the request goes out.
     *
     * Returns:
     *     The id to send as `X-Sotto-Turn-Id`.
     */
    fun begin(): String {
        end()
        return mint().also {
            recorder.record(it)
            current = it
        }
    }

    /** The current spoken turn ended; harmless when none is running. */
    fun end() {
        current?.let(recorder::forget)
        current = null
    }
}
