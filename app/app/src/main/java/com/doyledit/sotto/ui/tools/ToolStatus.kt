// SPDX-License-Identifier: AGPL-3.0-or-later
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
