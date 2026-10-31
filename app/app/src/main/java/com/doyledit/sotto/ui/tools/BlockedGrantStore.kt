// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.tools

import android.content.Context
import com.doyledit.sotto.settings.PreferenceBackend

/**
 * Remembers which capabilities the system will no longer show a permission dialog for, so the
 * Tools row keeps sending the owner to settings after a restart instead of offering one dead
 * "tap to allow". Holds capability keys only (never contact data), over the same preference seam
 * the other stores use.
 *
 * Arguments:
 *     prefs: Where the keys are kept.
 */
class BlockedGrantStore(private val prefs: PreferenceBackend) {
    /** The capability keys recorded as permanently denied. */
    fun load(): Set<String> = prefs.string(KEY)?.split(',')?.filter(String::isNotEmpty)?.toSet().orEmpty()

    /** Record [keys] as the whole set, removing the entry when it is empty. */
    fun save(keys: Set<String>) {
        prefs.putString(KEY, keys.sorted().joinToString(",").ifEmpty { null })
    }

    companion object {
        /** The preference file name; the data eraser clears it. */
        const val FILE: String = "tool_grant_prefs"

        private const val KEY = "blocked_capabilities"

        /** The store over this app's `SharedPreferences`. */
        fun forContext(context: Context): BlockedGrantStore {
            val prefs = PreferenceBackend.forFile(context, FILE)
            return BlockedGrantStore(prefs)
        }
    }
}
