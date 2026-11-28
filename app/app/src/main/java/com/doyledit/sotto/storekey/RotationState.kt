// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import android.content.Context
import com.doyledit.sotto.settings.PreferenceBackend

/**
 * What a finished rotation still owes, kept across a process death. Booleans, plus the node id (a
 * public key) of the Mac a pending key was made for. No secret is ever recorded here.
 */
interface RotationStateStore {
    /** The new key was promoted but the Mac was not yet told to delete its old-key copy. */
    var confirmOwed: Boolean

    /** The new key was promoted but the owner has not yet saved a backup of it. */
    var backupOwed: Boolean

    /**
     * The Mac a pending key was made for (its node id), or null when none or unknown. A key made
     * for one Mac is never offered to, or discarded by, another.
     */
    var pendingPeer: String?

    /**
     * The Mac whose rotation the owed confirm and backup belong to (its node id), or null when
     * unknown. Recorded by [owePromotion]; the confirm is sent only to that Mac.
     */
    var owedPeer: String?

    /**
     * Record, durably, that a promotion is about to happen: the backup is owed, and the confirm
     * too when [confirm]. Called BEFORE the rename that makes the new key active, so a kill right
     * after it can only leave a harmless nag, never a silent loss of the obligation.
     */
    fun owePromotion(confirm: Boolean) {
        owedPeer = pendingPeer
        backupOwed = true
        if (confirm) confirmOwed = true
    }
}

/**
 * The [RotationStateStore] over the app's preference seam.
 *
 * Arguments:
 *     prefs: Where the flags are kept. Erase clears the whole file.
 */
class PreferenceRotationStateStore(private val prefs: PreferenceBackend) : RotationStateStore {
    override var confirmOwed: Boolean
        get() = prefs.boolean(CONFIRM_OWED, false)
        set(value) = prefs.putBoolean(CONFIRM_OWED, value)

    override var backupOwed: Boolean
        get() = prefs.boolean(BACKUP_OWED, false)
        set(value) = prefs.putBoolean(BACKUP_OWED, value)

    override var pendingPeer: String?
        get() = prefs.string(PENDING_PEER)
        set(value) = prefs.putString(PENDING_PEER, value)

    override var owedPeer: String?
        get() = prefs.string(OWED_PEER)
        set(value) = prefs.putString(OWED_PEER, value)

    override fun owePromotion(confirm: Boolean) {
        prefs.putString(OWED_PEER, pendingPeer)
        prefs.putBooleanNow(BACKUP_OWED, true)
        if (confirm) prefs.putBooleanNow(CONFIRM_OWED, true)
    }

    companion object {
        /** The preference file name; the data eraser clears it. */
        const val FILE: String = "key_rotation_state"

        private const val CONFIRM_OWED = "confirm_owed"
        private const val BACKUP_OWED = "backup_owed"
        private const val PENDING_PEER = "pending_peer"
        private const val OWED_PEER = "owed_peer"

        /** The store over this app's `SharedPreferences`. */
        fun forContext(context: Context): RotationStateStore {
            val prefs = PreferenceBackend.forFile(context, FILE)
            return PreferenceRotationStateStore(prefs)
        }
    }
}
