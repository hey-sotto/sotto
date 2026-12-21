// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import com.doyledit.sotto.settings.FakePreferenceBackend
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MacTranscriptionPolicyTest {
    @Test
    fun theStoredPolicyIsOnWhenNothingHasBeenStored() {
        val backend = FakePreferenceBackend()
        assertTrue(PreferenceMacTranscriptionPolicy(backend).enabled())
    }

    @Test
    fun anExplicitOffStaysOff() {
        val backend = FakePreferenceBackend()
        val settings = PreferenceMacTranscriptionPolicy(backend)
        settings.setEnabled(false)
        assertFalse(PreferenceMacTranscriptionPolicy(backend).enabled())
        assertEquals(false, backend.boolean(PreferenceMacTranscriptionPolicy.KEY, true))
    }

    @Test
    fun theNoticeIsUnseenUntilAcknowledged() {
        val backend = FakePreferenceBackend()
        val settings = PreferenceMacTranscriptionPolicy(backend)
        assertFalse(settings.noticeSeen())
        settings.acknowledgeNotice()
        assertTrue(PreferenceMacTranscriptionPolicy(backend).noticeSeen())
        assertEquals(true, backend.boolean(PreferenceMacTranscriptionPolicy.NOTICE_KEY, false))
    }

    @Test
    fun acknowledgingTheNoticeNeverChangesTheToggle() {
        val backend = FakePreferenceBackend()
        val settings = PreferenceMacTranscriptionPolicy(backend)
        settings.setEnabled(false)
        settings.acknowledgeNotice()
        assertFalse(settings.enabled())
        settings.setEnabled(true)
        assertTrue(settings.noticeSeen())
    }

    @Test
    fun turningTheToggleOffOrOnNeverMarksTheNoticeSeen() {
        val settings = PreferenceMacTranscriptionPolicy(FakePreferenceBackend())
        settings.setEnabled(false)
        settings.setEnabled(true)
        assertFalse(settings.noticeSeen())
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
