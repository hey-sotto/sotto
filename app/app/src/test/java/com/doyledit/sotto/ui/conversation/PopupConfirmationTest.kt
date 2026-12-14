// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import org.junit.Assert.assertEquals
import org.junit.Test

class PopupConfirmationTest {
    @Test
    fun theApproveButtonNamesTheAction() {
        assertEquals("Send", confirmationApproveLabel("send_sms"))
        assertEquals("Call", confirmationApproveLabel("place_call"))
        assertEquals("Approve", confirmationApproveLabel("set_volume"))
    }
}
