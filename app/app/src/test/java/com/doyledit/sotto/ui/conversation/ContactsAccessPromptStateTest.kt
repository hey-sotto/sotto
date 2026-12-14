// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import com.doyledit.sotto.settings.FakePreferenceBackend
import com.doyledit.sotto.tools.Capability
import com.doyledit.sotto.tools.ContactsAccessRequests
import com.doyledit.sotto.ui.tools.BlockedGrantStore
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test

/** The conversation screen's contacts prompt: when it asks, what it says, and when it clears. */
class ContactsAccessPromptStateTest {
    private class FakeDevice : ContactsAccessDevice {
        var held = false
        var dialogLeft = false
        var allowed = 0
        var settingsOpened = 0

        override fun granted() = held

        override fun noDialogLeft() = dialogLeft

        override fun onAllowed() {
            allowed++
        }

        override fun openSettings() {
            settingsOpened++
        }
    }

    private val device = FakeDevice()
    private var launches = 0
    private val store = BlockedGrantStore(FakePreferenceBackend())
    private val state =
        ContactsAccessPromptState(device, store).also {
            it.launch = { launches++ }
        }

    @Before
    fun clearPending() {
        ContactsAccessRequests.takePending()
    }

    @Test
    fun aRefusedLookupShowsTheSystemDialog() {
        state.onNeeded()

        assertEquals(1, launches)
        assertNull(state.blocked)
    }

    @Test
    fun twoLookupsInOneTurnShowOneDialog() {
        state.onNeeded()
        state.onNeeded()

        assertEquals(1, launches)
    }

    @Test
    fun aDenialThatCanBeAskedAgainShowsAnAllowBanner() {
        state.onNeeded()
        state.onResult(allowed = false)

        assertEquals(false, state.blocked)
    }

    @Test
    fun aDenialWithNoDialogLeftSendsToSettingsAndIsRemembered() {
        device.dialogLeft = true
        state.onNeeded()
        state.onResult(allowed = false)
        assertEquals(true, state.blocked)

        // The next lookup does not launch a dialog that would answer instantly.
        state.onNeeded()
        assertEquals(1, launches)
        assertEquals(true, state.blocked)
    }

    @Test
    fun allowingClearsTheBannerAndTellsTheToolLoop() {
        device.dialogLeft = true
        state.onNeeded()
        state.onResult(allowed = false)

        state.onResult(allowed = true)

        assertNull(state.blocked)
        assertEquals(1, device.allowed)
    }

    @Test
    fun aGrantMadeInSettingsClearsTheBannerOnResume() {
        device.dialogLeft = true
        state.onNeeded()
        state.onResult(allowed = false)
        device.held = true

        state.onResume()

        assertNull(state.blocked)
    }

    @Test
    fun aRequestRaisedInTheBackgroundIsAskedOnResume() {
        ContactsAccessRequests.raise()

        state.onResume()

        assertEquals(1, launches)
    }

    @Test
    fun aRequestRaisedWhileTheDialogWasUpIsNotAskedAgainAfterADenial() {
        state.onNeeded()
        ContactsAccessRequests.raise()
        state.onResult(allowed = false)

        state.onResume()

        assertEquals(1, launches)
    }

    @Test
    fun theSettingsButtonOpensSettings() {
        state.openSettings()

        assertEquals(1, device.settingsOpened)
        assertNull(state.blocked)
    }

    @Test
    fun returningFromThePopupsPermissionScreenWithAGrantClearsTheBanner() {
        state.onNeeded()
        device.held = true

        state.onReturned()

        assertNull(state.blocked)
    }

    @Test
    fun returningWithAPlainRefusalOffersAllowAgain() {
        state.onNeeded()

        state.onReturned()

        assertEquals(false, state.blocked)
    }

    @Test
    fun returningAfterDontAskAgainOffersSettingsAndAsksNoMore() {
        state.onNeeded()
        store.save(store.load() + Capability.CONTACTS)

        state.onReturned()

        assertEquals(true, state.blocked)
        state.onNeeded()
        assertEquals(1, launches)
    }

    @Test
    fun returningLetsALaterLookupAskAgain() {
        state.onNeeded()
        state.onReturned()

        state.onNeeded()

        assertEquals(2, launches)
    }

    @Test
    fun theReturnFlagIsTakenOnceAfterThePermissionScreenAnswers() {
        ContactsAccessRequests.takeReturned()
        ContactsAccessRequests.answered()

        assertEquals(true, ContactsAccessRequests.takeReturned())
        assertEquals(false, ContactsAccessRequests.takeReturned())
    }
}
