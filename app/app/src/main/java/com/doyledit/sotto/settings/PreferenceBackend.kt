// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.settings

import android.content.Context
import android.content.SharedPreferences

/**
 * The narrow key-value seam every app preference store is built over.
 *
 * Sotto's UI preferences are read synchronously during composition (the theme decides the
 * first frame's palette, the text scale decides the transcript's type size), which is why they
 * sit on [SharedPreferences] rather than DataStore, exactly as
 * [com.doyledit.sotto.ui.onboarding.OnboardingCompletionStore] documents for the start
 * destination. Android's `SharedPreferences` returns nothing usable in a JVM unit test, so the
 * stores depend on this interface instead and the tests supply an in-memory fake.
 */
interface PreferenceBackend {
    /** The stored string for [key], or null when unset. */
    fun string(key: String): String?

    /** Store [value] under [key], or remove the key when [value] is null. */
    fun putString(
        key: String,
        value: String?,
    )

    /** The stored float for [key], or [fallback] when unset. */
    fun float(
        key: String,
        fallback: Float,
    ): Float

    /** Store [value] under [key]. */
    fun putFloat(
        key: String,
        value: Float,
    )

    /** The stored int for [key], or [fallback] when unset. */
    fun int(
        key: String,
        fallback: Int,
    ): Int

    /** Store [value] under [key]. */
    fun putInt(
        key: String,
        value: Int,
    )

    /** The stored boolean for [key], or [fallback] when unset. */
    fun boolean(
        key: String,
        fallback: Boolean,
    ): Boolean

    /** Store [value] under [key]. */
    fun putBoolean(
        key: String,
        value: Boolean,
    )

    /**
     * Store [value] under [key] and wait until it is on disk, throwing when it could not be written.
     * For a flag that must outlive a process kill right after (a low-memory kill does not flush an
     * `apply()`); the default is the ordinary write, for the in-memory fakes.
     */
    fun putBooleanNow(
        key: String,
        value: Boolean,
    ) = putBoolean(key, value)

    /** Drop every value in this preference file (the settings-screen data reset). */
    fun clear()

    companion object {
        /** The backend over the named `SharedPreferences` file in [context]. */
        fun forFile(
            context: Context,
            name: String,
        ): PreferenceBackend {
            val prefs = context.applicationContext.getSharedPreferences(name, Context.MODE_PRIVATE)
            return SharedPreferenceBackend(prefs)
        }
    }
}

/** The on-device [PreferenceBackend]: one `SharedPreferences` file. */
class SharedPreferenceBackend(
    private val prefs: SharedPreferences,
) : PreferenceBackend {
    override fun string(key: String): String? = prefs.getString(key, null)

    override fun putString(
        key: String,
        value: String?,
    ) {
        prefs.edit().putString(key, value).apply()
    }

    override fun float(
        key: String,
        fallback: Float,
    ): Float = prefs.getFloat(key, fallback)

    override fun putFloat(
        key: String,
        value: Float,
    ) {
        prefs.edit().putFloat(key, value).apply()
    }

    override fun int(
        key: String,
        fallback: Int,
    ): Int = prefs.getInt(key, fallback)

    override fun putInt(
        key: String,
        value: Int,
    ) {
        prefs.edit().putInt(key, value).apply()
    }

    override fun boolean(
        key: String,
        fallback: Boolean,
    ): Boolean = prefs.getBoolean(key, fallback)

    override fun putBoolean(
        key: String,
        value: Boolean,
    ) {
        prefs.edit().putBoolean(key, value).apply()
    }

    override fun putBooleanNow(
        key: String,
        value: Boolean,
    ) {
        check(prefs.edit().putBoolean(key, value).commit()) { "the preference could not be written" }
    }

    override fun clear() {
        prefs.edit().clear().apply()
    }
}
