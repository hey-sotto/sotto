// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto

import android.content.Intent
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The wake-word re-arm receiver only fires on the two system events that tear the process down
 * (an app update or a reboot), so the wake word comes back on its own instead of staying dead
 * until the app is next opened. These pin the action matching, which is the easy thing to get
 * subtly wrong (`MY_PACKAGE_REPLACED`, delivered to the updated app, not the broadcast-to-all
 * `PACKAGE_REPLACED`).
 */
class WakeWordReArmReceiverTest {
    @Test
    fun reArmsOnBootCompleted() {
        assertTrue(isReArmAction(Intent.ACTION_BOOT_COMPLETED))
    }

    @Test
    fun reArmsAfterAnAppUpdate() {
        assertTrue(isReArmAction(Intent.ACTION_MY_PACKAGE_REPLACED))
    }

    @Test
    fun ignoresTheBroadcastToAllPackageReplaced() {
        // ACTION_PACKAGE_REPLACED is broadcast for every app's update, not just ours; re-arming
        // on it would react to unrelated updates. Only the self-targeted MY_PACKAGE_REPLACED counts.
        assertFalse(isReArmAction(Intent.ACTION_PACKAGE_REPLACED))
    }

    @Test
    fun ignoresUnrelatedActionsAndNull() {
        assertFalse(isReArmAction(Intent.ACTION_BATTERY_LOW))
        assertFalse(isReArmAction(null))
    }
}
