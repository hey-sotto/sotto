// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import com.doyledit.sotto.settings.PreferenceBackend

/**
 * Whether this phone may send dictation audio to the Mac at all. It sits in front of every
 * upload, so nothing leaves the phone unless it says yes. The stored value defaults to on, and
 * an upload still needs a paired Mac that runs the recognizer over a fast link, so on is inert on
 * a phone with no such Mac.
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
 * The policy plus what the Settings screen changes: the toggle and the one-time notice.
 * Acknowledging the notice never changes the toggle, and the toggle never needs the notice.
 */
interface MacTranscriptionSettings : MacTranscriptionPolicy {
    /** Persist the toggle. Takes effect on the next capture. */
    fun setEnabled(enabled: Boolean)

    /** True once the owner has dismissed the one-time notice. */
    fun noticeSeen(): Boolean

    /** Record that the notice was dismissed. */
    fun acknowledgeNotice()
}

/**
 * The persisted settings: two booleans in the preference file. The toggle reads on until
 * something stores a value, so every paired phone and existing install starts on with no
 * migration, and a data wipe returns both the default and the notice.
 *
 * Arguments:
 *     prefs: The backing store (a `SharedPreferences` file on the device).
 */
class PreferenceMacTranscriptionPolicy(
    private val prefs: PreferenceBackend,
) : MacTranscriptionSettings {
    override fun enabled(): Boolean = prefs.boolean(KEY, true)

    override fun setEnabled(enabled: Boolean) = prefs.putBoolean(KEY, enabled)

    override fun noticeSeen(): Boolean = prefs.boolean(NOTICE_KEY, false)

    override fun acknowledgeNotice() = prefs.putBoolean(NOTICE_KEY, true)

    companion object {
        /** The preference file this policy is stored in. It is erased with the other settings. */
        const val FILE = "mac_stt_prefs"

        /** The key holding the toggle; absent reads as on. */
        const val KEY = "mac_transcription"

        /** The key holding whether the one-time notice was dismissed; absent reads as unseen. */
        const val NOTICE_KEY = "mac_transcription_notice_seen"
    }
}
