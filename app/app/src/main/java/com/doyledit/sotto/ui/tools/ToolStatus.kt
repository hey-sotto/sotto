// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.tools

import com.doyledit.sotto.tools.Capability
import com.doyledit.sotto.tools.CapabilityProbe
import com.doyledit.sotto.tools.CatalogTool

/**
 * The permission line under a tool on the Tools screen: whether the tool needs anything from
 * this phone and whether it holds it.
 *
 * Arguments:
 *     tool: The catalog tool.
 *     granted: The capability keys the phone holds right now.
 */
fun toolStatusLabel(
    tool: CatalogTool,
    granted: Set<String>,
): String {
    val capability = tool.capability
    return when {
        !tool.runsOnPhone || capability == null -> "Runs on your Mac"
        capability in CapabilityProbe.UNGATED_CAPABILITIES -> "No permission needed"
        capability in granted -> "Permission granted"
        capability == Capability.NOTIFICATIONS -> "Needs notification access"
        capability == Capability.SHIZUKU || capability == Capability.LOCATION -> "Needs Shizuku"
        else -> "Permission needed"
    }
}

/**
 * The line offering a companion grant an enabled tool is missing, or null when it has none to
 * offer: "Contacts access off, tap to allow" under `send_sms` and `place_call`. A tool enabled
 * before the app asked for contacts never sees the enable-time dialog, so the row has to.
 *
 * Arguments:
 *     tool: The catalog tool.
 *     granted: The capability keys the phone holds right now.
 *     blocked: Capability keys whose permission the system will no longer ask for.
 */
fun companionAccessNote(
    tool: CatalogTool,
    granted: Set<String>,
    blocked: Set<String> = emptySet(),
): String? {
    val missing =
        CapabilityProbe.companionCapabilities(tool.capability.takeIf { tool.runsOnPhone })
            .filter { it !in granted }
    return when {
        missing.isEmpty() -> null
        // The system will not show its dialog again, so a tap has to go to the settings page.
        missing.any { it in blocked } -> "Contacts access off, open settings to allow"
        else -> "Contacts access off, tap to allow"
    }
}

/**
 * What the notice above the Tools list says, or null when there is nothing to say: loading,
 * the reason there is nothing to list, a refresh that failed while older tools are still shown,
 * or that the list is the Mac's last copy.
 */
fun catalogNotice(list: ToolsListState): String? =
    when {
        list.loading && list.tools.isEmpty() -> "Loading the tool list from your Mac."
        list.error != null && list.tools.isEmpty() -> list.error
        list.error != null -> "Could not refresh the list: ${list.error}"
        list.fromCache -> "Your Mac is out of reach. This is the list it last sent."
        else -> null
    }

/**
 * The note under a tool the Mac is withholding, or null when the Mac offers it. A reason this
 * build does not know still gets the generic line, since any reason means unavailable.
 */
fun unavailableNote(tool: CatalogTool): String? =
    when {
        !tool.unavailable -> null
        tool.unavailableReason == NO_SEARCH_BACKEND ->
            "Off until your Mac has a search server. See Web search in sotto's settings on your Mac."
        else -> "Not available on your Mac right now."
    }

private const val NO_SEARCH_BACKEND = "no_search_backend"
