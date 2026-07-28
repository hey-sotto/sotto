// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.assist

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [AssistantRoleController] and the pre-Q settings reading behind it (issue
 * #289). Holding the assistant role is what makes the gesture reach Sotto at all, so the
 * controller has to report the live answer (the user leaves the app to grant it and comes
 * back), and the legacy `assistant` secure setting has to be read as a component, not a
 * string compare that a similarly named package could satisfy.
 */
class AssistantRoleTest {
    @Test
    fun `the controller reports the source status at construction`() {
        val controller = AssistantRoleController { AssistantRoleStatus.AVAILABLE }

        assertEquals(AssistantRoleStatus.AVAILABLE, controller.status.value)
        assertTrue(controller.canRequest)
        assertFalse(controller.holdsRole)
    }

    @Test
    fun `refresh picks up a role granted while the user was away`() {
        var status = AssistantRoleStatus.AVAILABLE
        val controller = AssistantRoleController { status }

        status = AssistantRoleStatus.HELD
        assertEquals(AssistantRoleStatus.HELD, controller.refresh())

        assertEquals(AssistantRoleStatus.HELD, controller.status.value)
        assertTrue(controller.holdsRole)
        assertFalse(controller.canRequest)
    }

    @Test
    fun `refresh picks up a role the user handed to another app`() {
        var status = AssistantRoleStatus.HELD
        val controller = AssistantRoleController { status }

        status = AssistantRoleStatus.AVAILABLE
        controller.refresh()

        assertFalse(controller.holdsRole)
        assertTrue(controller.canRequest)
    }

    @Test
    fun `a device with no assistant role can neither hold nor request it`() {
        val controller = AssistantRoleController { AssistantRoleStatus.UNSUPPORTED }

        assertFalse(controller.holdsRole)
        assertFalse(controller.canRequest)
    }

    @Test
    fun `the legacy assistant setting names this app by its component`() {
        assertTrue(AssistantRoleSettings.holdsAssistant("$PACKAGE/.assist.SottoVoiceInteractionService", PACKAGE))
    }

    @Test
    fun `the legacy assistant setting may name a bare package`() {
        assertTrue(AssistantRoleSettings.holdsAssistant(PACKAGE, PACKAGE))
    }

    @Test
    fun `a different assistant does not count as this app`() {
        assertFalse(AssistantRoleSettings.holdsAssistant("com.other.assistant/.Service", PACKAGE))
    }

    @Test
    fun `a package that merely starts with ours does not count as this app`() {
        assertFalse(AssistantRoleSettings.holdsAssistant("$PACKAGE.clone/.Service", PACKAGE))
    }

    @Test
    fun `no assistant set at all is not this app`() {
        assertFalse(AssistantRoleSettings.holdsAssistant(null, PACKAGE))
        assertFalse(AssistantRoleSettings.holdsAssistant("", PACKAGE))
    }

    private companion object {
        const val PACKAGE = "com.doyledit.sotto"
    }
}
