// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.tools

import com.doyledit.sotto.tools.CatalogTool
import com.doyledit.sotto.tools.control.Risk
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** The permission line and the catalog notice on the Tools screen. */
class ToolStatusTest {
    private fun phone(capability: String?) = CatalogTool("t", "T", "d", Risk.LOW, "phone", capability)

    @Test
    fun locationNeedsShizukuUntilGranted() {
        assertEquals("Needs Shizuku", toolStatusLabel(phone("location"), emptySet()))
        assertEquals("Permission granted", toolStatusLabel(phone("location"), setOf("location")))
    }

    @Test
    fun aMacToolRunsOnTheMac() {
        assertEquals("Runs on your Mac", toolStatusLabel(phone(null).copy(executor = "mac"), emptySet()))
    }

    @Test
    fun noticeSaysWhyTheListIsShortStaleOrFailedToRefresh() {
        val tools = listOf(phone("sms"))
        assertEquals("Loading the tool list from your Mac.", catalogNotice(ToolsListState(loading = true)))
        assertEquals("boom", catalogNotice(ToolsListState(loading = false, error = "boom")))
        // The error is not hidden just because older tools are still on screen.
        assertEquals(
            "Could not refresh the list: boom",
            catalogNotice(ToolsListState(loading = false, tools = tools, error = "boom")),
        )
        assertEquals(
            "Your Mac is out of reach. This is the list it last sent.",
            catalogNotice(ToolsListState(loading = false, tools = tools, fromCache = true)),
        )
        assertNull(catalogNotice(ToolsListState(loading = false, tools = tools)))
    }
}
