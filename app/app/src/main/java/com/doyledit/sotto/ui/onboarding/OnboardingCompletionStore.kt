// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.onboarding

import android.content.Context

/**
 * The persisted "onboarding has run" flag, so a fresh install is guided exactly once.
 *
 * Backed by [android.content.SharedPreferences] rather than DataStore because the read is
 * synchronous by necessity: it picks the navigation graph's start destination, and an
 * asynchronous read would paint the conversation for a frame before replacing it with the
 * welcome. It is one boolean, written once.
 *
 * Arguments:
 *     context: Any context; the application context is used.
 */
class OnboardingCompletionStore(context: Context) : OnboardingCompletion {
    private val prefs = context.applicationContext.getSharedPreferences(FILE, Context.MODE_PRIVATE)

    override fun isComplete(): Boolean = prefs.getBoolean(KEY_COMPLETE, false)

    override fun markComplete() {
        prefs.edit().putBoolean(KEY_COMPLETE, true).apply()
    }

    companion object {
        /** The preference file this flag lives in, cleared by the settings data reset. */
        const val FILE: String = "onboarding"

        private const val KEY_COMPLETE = "complete"
    }
}
