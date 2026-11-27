// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import android.content.Context
import com.doyledit.sotto.settings.PreferenceBackend

/**
 * What a finished rotation still owes, kept across a process death. Booleans only: no key or
 * Mac data is ever recorded here.
 */
interface RotationStateStore {
    /** The new key was promoted but the Mac was not yet told to delete its old-key copy. */
    var confirmOwed: Boolean

    /** The new key was promoted but the owner has not yet saved a backup of it. */
    var backupOwed: Boolean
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

    companion object {
        /** The preference file name; the data eraser clears it. */
        const val FILE: String = "key_rotation_state"

        private const val CONFIRM_OWED = "confirm_owed"
        private const val BACKUP_OWED = "backup_owed"

        /** The store over this app's `SharedPreferences`. */
        fun forContext(context: Context): RotationStateStore {
            val prefs = PreferenceBackend.forFile(context, FILE)
            return PreferenceRotationStateStore(prefs)
        }
    }
}
