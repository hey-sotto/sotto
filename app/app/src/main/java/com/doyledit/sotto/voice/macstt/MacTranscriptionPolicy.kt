// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import com.doyledit.sotto.settings.PreferenceBackend

/**
 * Whether this phone may send dictation audio to the Mac at all. It sits in front of every
 * upload, so nothing leaves the phone unless it says yes. The setting and its one-time notice
 * belong to the Mac transcription settings issue; until then the stored value defaults to off.
 */
fun interface MacTranscriptionPolicy {
    /** True when a capture may be uploaded. Read at every capture start. */
    fun enabled(): Boolean

    companion object {
        /** Never uploads. */
        val Off: MacTranscriptionPolicy = MacTranscriptionPolicy { false }
    }
}

/**
 * The persisted policy: one boolean in the preference file, false until something sets it.
 *
 * Arguments:
 *     prefs: The backing store (a `SharedPreferences` file on the device).
 */
class PreferenceMacTranscriptionPolicy(
    private val prefs: PreferenceBackend,
) : MacTranscriptionPolicy {
    override fun enabled(): Boolean = prefs.boolean(KEY, false)

    companion object {
        /** The preference file this policy is stored in. It is erased with the other settings. */
        const val FILE = "mac_stt_prefs"

        /** The key holding the boolean. */
        const val KEY = "mac_transcription"
    }
}
