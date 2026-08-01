// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import com.doyledit.sotto.transport.LinkStatus
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * The drawer footer's link label. It used to be a hardcoded "Connected" that ignored the real
 * [LinkStatus], so the sidebar claimed a live link while connecting, offline, or unpaired. These
 * pin that the label now tracks the actual state.
 */
class DrawerLinkLabelTest {
    @Test
    fun onlineReadsConnected() {
        assertEquals("Connected", drawerLinkLabel(LinkStatus.Online))
    }

    @Test
    fun connectingReadsConnecting() {
        assertEquals("Connecting…", drawerLinkLabel(LinkStatus.Connecting))
    }

    @Test
    fun offlineReadsOffline() {
        // An unpaired or unreachable phone sits at Connecting/Offline, never "Connected".
        assertEquals("Offline", drawerLinkLabel(LinkStatus.Offline))
    }
}
