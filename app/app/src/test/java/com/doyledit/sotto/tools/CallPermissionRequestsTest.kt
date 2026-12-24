// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/** The request holder for `CALL_PHONE`: data-free, pending until a screen takes it. */
class CallPermissionRequestsTest {
    @Before
    fun clear() {
        CallPermissionRequests.takePending()
        CallPermissionRequests.takeReturned()
        ContactsAccessRequests.takePending()
    }

    @Test
    fun aRaisedRequestStaysPendingUntilAScreenTakesItOnce() {
        assertFalse(CallPermissionRequests.takePending())

        CallPermissionRequests.raise()

        assertTrue(CallPermissionRequests.takePending())
        assertFalse("taking clears it", CallPermissionRequests.takePending())
    }

    @Test
    fun theReturnedFlagIsSetByAnsweredAndClearedByTakingIt() {
        CallPermissionRequests.answered()

        assertTrue(CallPermissionRequests.takeReturned())
        assertFalse(CallPermissionRequests.takeReturned())
    }

    @Test
    fun callAndContactsRequestsDoNotShareState() {
        CallPermissionRequests.raise()

        assertFalse(ContactsAccessRequests.takePending())
        assertTrue(CallPermissionRequests.takePending())
    }

    @Test
    fun theDeniedMessageSaysWhatStopsAndHowToFixItWithoutNamingAnyone() {
        val ask = CallAccess.deniedMessage(blocked = false)
        val settings = CallAccess.deniedMessage(blocked = true)

        assertEquals("Call permission is off, so sotto can't place calls. Allow it to make calls.", ask)
        assertTrue(settings.contains("open settings"))
    }
}
