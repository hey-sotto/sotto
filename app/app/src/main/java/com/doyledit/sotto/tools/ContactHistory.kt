// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import android.content.Context
import com.doyledit.sotto.settings.PreferenceBackend
import kotlinx.serialization.Serializable
import kotlinx.serialization.SerializationException
import kotlinx.serialization.json.Json

/**
 * How often Sotto itself has texted or called one contact.
 *
 * Arguments:
 *     count: How many times a `send_sms` or `place_call` to the contact actually ran.
 *     lastUsedMillis: When the most recent one ran, in epoch milliseconds.
 */
@Serializable
data class ContactUse(val count: Int, val lastUsedMillis: Long)

/**
 * Sotto's own record of whom it has texted or called (issue #450), which ranks the contacts the
 * speech recognizer is biased toward. Android stopped exposing contact frequency in Q
 * (`TIMES_CONTACTED` is always 0), and the call log and SMS store are hard-restricted, so this is
 * the one usage signal Sotto can have without asking for more than `READ_CONTACTS`. It lives
 * only on the phone, keyed by the contact's lookup key, and is never sent to the Mac.
 */
interface ContactHistory {
    /** Every recorded contact, by lookup key. */
    fun uses(): Map<String, ContactUse>

    /**
     * Count one executed text or call to the contact with [contactKey].
     *
     * Arguments:
     *     contactKey: The contact's lookup key.
     */
    fun record(contactKey: String)

    companion object {
        /** A history that records nothing, for executors built without one. */
        val NONE: ContactHistory =
            object : ContactHistory {
                override fun uses(): Map<String, ContactUse> = emptyMap()

                override fun record(contactKey: String) = Unit
            }
    }
}

/**
 * The [ContactHistory] over one preference file. Nothing is cached in memory, so the data
 * eraser clearing the file through [PreferenceBackend.clear] is enough to empty it. It keeps at
 * most [MAX_ENTRIES] contacts: the one just recorded always stays, and the least used (then the
 * least recent) of the others make room, so a new contact can always get in. Every instance
 * shares one lock, since the SMS executor, the call executor and the speech bias each build their
 * own store over the same file and a read-modify-write per instance would lose counts.
 *
 * Arguments:
 *     prefs: The preference file holding the history.
 *     now: The clock a use is stamped with.
 */
class ContactHistoryStore(
    private val prefs: PreferenceBackend,
    private val now: () -> Long = System::currentTimeMillis,
) : ContactHistory {
    override fun uses(): Map<String, ContactUse> =
        synchronized(LOCK) {
            val stored = prefs.string(KEY) ?: return emptyMap()
            // A file this build cannot read is treated as empty rather than failing a capture.
            try {
                JSON.decodeFromString<Map<String, ContactUse>>(stored)
            } catch (_: SerializationException) {
                emptyMap()
            } catch (_: IllegalArgumentException) {
                emptyMap()
            }
        }

    override fun record(contactKey: String) {
        if (contactKey.isBlank()) return
        synchronized(LOCK) {
            val others = uses().toMutableMap()
            val previous = others.remove(contactKey)
            val recorded = ContactUse((previous?.count ?: 0) + 1, now())
            val kept =
                others.entries
                    .sortedWith(
                        compareByDescending<Map.Entry<String, ContactUse>> { it.value.count }
                            .thenByDescending { it.value.lastUsedMillis },
                    )
                    .take(MAX_ENTRIES - 1)
                    .associate { it.key to it.value } + (contactKey to recorded)
            prefs.putString(KEY, JSON.encodeToString(kept))
        }
    }

    companion object {
        /** The preference file name; the data eraser clears it. */
        const val FILE: String = "contact_history_prefs"

        /** The most contacts the history keeps. */
        const val MAX_ENTRIES: Int = 200

        private const val KEY = "uses"

        /** One lock for every instance: they all read and rewrite the same file. */
        private val LOCK = Any()
        private val JSON = Json { ignoreUnknownKeys = true }

        /** The store over this app's `SharedPreferences`. */
        fun forContext(context: Context): ContactHistoryStore {
            val prefs = PreferenceBackend.forFile(context, FILE)
            return ContactHistoryStore(prefs)
        }
    }
}
