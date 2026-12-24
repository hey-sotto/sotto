// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import com.doyledit.sotto.settings.FakePreferenceBackend
import com.doyledit.sotto.tools.CallPermissionRequests
import com.doyledit.sotto.tools.Capability
import com.doyledit.sotto.tools.ContactsAccessRequests
import com.doyledit.sotto.ui.tools.BlockedGrantStore
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/** The conversation screen's call-permission prompt: the same flow as contacts, on its own signal and key. */
class CallPermissionPromptStateTest {
    private class FakeDevice : PermissionDevice {
        var held = false
        var dialogLeft = false
        var allowed = 0

        override fun granted() = held

        override fun noDialogLeft() = dialogLeft

        override fun onAllowed() {
            allowed++
        }

        override fun openSettings() = Unit
    }

    private val device = FakeDevice()
    private var launches = 0
    private val store = BlockedGrantStore(FakePreferenceBackend())
    private val state =
        PermissionPromptState(device, store, PermissionKind.CALL).also { it.launch = { launches++ } }

    @Before
    fun clearPending() {
        CallPermissionRequests.takePending()
        ContactsAccessRequests.takePending()
        CallPermissionRequests.takeReturned()
        ContactsAccessRequests.takeReturned()
    }

    @Test
    fun aRefusedCallShowsTheSystemDialogOnce() {
        state.onNeeded()
        state.onNeeded()

        assertEquals(1, launches)
        assertNull(state.blocked)
    }

    @Test
    fun aDenialWithNoDialogLeftIsRememberedUnderTheCallKeyAndNotTheContactsKey() {
        device.dialogLeft = true
        state.onNeeded()
        state.onResult(allowed = false)

        assertEquals(true, state.blocked)
        assertEquals(setOf(Capability.PHONE_CALL), store.load())
        state.onNeeded()
        assertEquals("no dialog that would answer instantly", 1, launches)
    }

    @Test
    fun anAllowedAnswerClearsTheDenialAndTellsTheToolLoop() {
        store.save(setOf(Capability.PHONE_CALL, Capability.CONTACTS))
        state.onResult(allowed = true)

        assertNull(state.blocked)
        assertEquals(setOf(Capability.CONTACTS), store.load())
        assertEquals(1, device.allowed)
    }

    @Test
    fun theBannerSaysCallsNotContacts() {
        device.dialogLeft = true
        state.onNeeded()
        state.onResult(allowed = false)

        assertTrue(state.message()!!.contains("place calls"))
        assertFalse(state.message()!!.contains("Contacts"))
    }

    @Test
    fun aRequestRaisedWhileAnotherScreenWasAwayIsTakenOnResume() {
        CallPermissionRequests.raise()
        state.onResume()

        assertEquals(1, launches)
        assertFalse(CallPermissionRequests.takePending())
    }

    @Test
    fun aGrantMadeInSettingsClearsTheBannerAndTellsTheToolLoop() {
        device.dialogLeft = true
        state.onNeeded()
        state.onResult(allowed = false)
        assertEquals(true, state.blocked)

        device.held = true
        state.onResume()

        assertNull(state.blocked)
        assertEquals("the Mac must hear phone_call is granted", 1, device.allowed)
    }

    @Test
    fun aGrantMadeInSettingsWithNoBannerShowingIsReReported() {
        device.held = true
        state.onResume()

        assertEquals(1, device.allowed)
    }

    @Test
    fun nothingPokesWhenTheGrantDidNotChange() {
        state.onResume()
        state.onResume()
        assertEquals(0, device.allowed)

        device.held = true
        state.onResume()
        state.onResume()
        assertEquals("only the flip is reported", 1, device.allowed)
    }

    @Test
    fun aGrantHeldFromTheStartIsNotReReported() {
        device.held = true
        val fresh = PermissionPromptState(device, store, PermissionKind.CALL)

        fresh.onResume()

        assertEquals(0, device.allowed)
    }

    @Test
    fun aCallAnswerReopensOnlyTheCallPromptAndShowsItsOwnBannerOnReturn() {
        // The wake popup's permission screen records "don't ask again" under its kind, flags the
        // return on that kind's signal, and the reopened popup reads it as the overlay does.
        store.save(setOf(Capability.PHONE_CALL))
        CallPermissionRequests.answered()
        val contacts = PermissionPromptState(FakeDevice(), store, PermissionKind.CONTACTS)

        assertFalse("the contacts popup is not reopened by a call answer", ContactsAccessRequests.takeReturned())
        assertTrue(CallPermissionRequests.takeReturned())
        state.onReturned()
        if (ContactsAccessRequests.takeReturned()) contacts.onReturned()

        assertEquals(true, state.blocked)
        assertNull(contacts.blocked)
        assertTrue(state.message()!!.contains("open settings"))
    }

    @Test
    fun aContactsAnswerDoesNotReopenTheCallPrompt() {
        ContactsAccessRequests.answered()

        assertFalse(CallPermissionRequests.takeReturned())
        assertTrue(ContactsAccessRequests.takeReturned())
    }
}
