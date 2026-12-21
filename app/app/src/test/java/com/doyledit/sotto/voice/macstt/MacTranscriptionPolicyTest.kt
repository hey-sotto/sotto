// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import com.doyledit.sotto.settings.FakePreferenceBackend
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MacTranscriptionPolicyTest {
    @Test
    fun theStoredPolicyIsOffUntilSomethingTurnsItOn() {
        val backend = FakePreferenceBackend()
        assertFalse(PreferenceMacTranscriptionPolicy(backend).enabled())
    }

    @Test
    fun theStoredPolicyReadsTheBooleanOnEveryCall() {
        val backend = FakePreferenceBackend()
        val policy = PreferenceMacTranscriptionPolicy(backend)
        backend.putBoolean(PreferenceMacTranscriptionPolicy.KEY, true)
        assertTrue(policy.enabled())
        backend.putBoolean(PreferenceMacTranscriptionPolicy.KEY, false)
        assertFalse(policy.enabled())
    }

    @Test
    fun theOffPolicyIsAlwaysOff() {
        assertFalse(MacTranscriptionPolicy.Off.enabled())
    }
}
