// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * Unit tests for [shizukuGrantState], the pure mapping from the raw Shizuku binder status to
 * the grant state the gate and the `caps.report` `shizuku` flag act on (docs/specs/tools.md
 * sections 4.3 and 6.2). Off by default: only a live binder holding the permission is
 * [ShizukuGrantState.Granted].
 */
class ShizukuGrantTest {
    @Test
    fun absentBinderIsUnavailable() {
        assertEquals(ShizukuGrantState.Unavailable, shizukuGrantState(ShizukuBinderStatus.Absent))
    }

    @Test
    fun liveBinderWithoutPermissionIsNotGranted() {
        assertEquals(
            ShizukuGrantState.NotGranted,
            shizukuGrantState(ShizukuBinderStatus.Alive(permissionGranted = false)),
        )
    }

    @Test
    fun liveBinderWithPermissionIsGranted() {
        assertEquals(
            ShizukuGrantState.Granted,
            shizukuGrantState(ShizukuBinderStatus.Alive(permissionGranted = true)),
        )
    }
}
