// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.settings

/**
 * An in-memory [PreferenceBackend] for the JVM unit tests. The real backend is
 * `android.content.SharedPreferences`, which returns nothing useful in an unmocked unit
 * test, so every preference store is built over this seam and tested against this fake.
 */
class FakePreferenceBackend(
    initial: Map<String, Any> = emptyMap(),
) : PreferenceBackend {
    private val values = initial.toMutableMap()

    /** How many times [clear] has been called, so an erase can be asserted on. */
    var clears: Int = 0
        private set

    /** The keys currently held, for asserting what a write actually stored. */
    val keys: Set<String> get() = values.keys

    override fun string(key: String): String? = values[key] as String?

    override fun putString(
        key: String,
        value: String?,
    ) {
        if (value == null) values.remove(key) else values[key] = value
    }

    override fun float(
        key: String,
        fallback: Float,
    ): Float = values[key] as Float? ?: fallback

    override fun putFloat(
        key: String,
        value: Float,
    ) {
        values[key] = value
    }

    override fun int(
        key: String,
        fallback: Int,
    ): Int = values[key] as Int? ?: fallback

    override fun putInt(
        key: String,
        value: Int,
    ) {
        values[key] = value
    }

    override fun boolean(
        key: String,
        fallback: Boolean,
    ): Boolean = values[key] as Boolean? ?: fallback

    override fun putBoolean(
        key: String,
        value: Boolean,
    ) {
        values[key] = value
    }

    /** Keys written through [putBooleanNow], in order, so a test can tell a flushed write from an `apply()`. */
    val syncWrites = mutableListOf<String>()

    override fun putBooleanNow(
        key: String,
        value: Boolean,
    ) {
        syncWrites += key
        putBoolean(key, value)
    }

    override fun clear() {
        clears++
        values.clear()
    }
}
