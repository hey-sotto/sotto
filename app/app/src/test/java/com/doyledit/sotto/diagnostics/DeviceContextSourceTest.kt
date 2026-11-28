// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import org.junit.Assert.assertEquals
import org.junit.Test

/** A system read that throws must not reach the dial it describes. */
class DeviceContextSourceTest {
    @Test
    fun aReadThatThrowsGivesTheDefault() {
        assertEquals(false, readOrDefault(false) { throw IllegalStateException("binder died") })
        assertEquals(NetworkKind.OTHER, readOrDefault(NetworkKind.OTHER) { throw SecurityException("denied") })
    }

    @Test
    fun aReadThatWorksGivesItsValue() {
        assertEquals(true, readOrDefault(false) { true })
    }
}
