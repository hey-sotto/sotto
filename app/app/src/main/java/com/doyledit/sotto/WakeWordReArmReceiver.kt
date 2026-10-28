// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build

/**
 * Re-arms the hotword loop after the process is torn down by something other than the user:
 * an app update ([Intent.ACTION_MY_PACKAGE_REPLACED]) or a device reboot
 * ([Intent.ACTION_BOOT_COMPLETED]). The [WakeWordService] is `START_NOT_STICKY` and the
 * process does not survive either event, so without this the wake word stays dead until the
 * user next opens the app.
 *
 * How it re-arms depends on the platform, because Android 14+ (`UPSIDE_DOWN_CAKE`) denies
 * microphone access to any foreground service started from the background, and holding the
 * assistant role (issue #289) does not lift that (verified on device: the boot-time start is
 * allowed but the mic is stripped and the service crash-loops). So on 14+ this posts a
 * dismissible "tap to resume" notification ([WakeWordService.postReArmPrompt]) whose tap opens
 * the app and re-arms from the foreground, rather than starting a service that cannot listen.
 * On older releases a background `microphone` foreground service can still start from a boot
 * broadcast, so there it takes the silent path ([WakeWordService.start]). Both are gated on
 * [WakeWord.isArmed], so nothing happens when the wake word is off or the mic is not granted.
 */
class WakeWordReArmReceiver : BroadcastReceiver() {
    override fun onReceive(
        context: Context,
        intent: Intent,
    ) {
        if (!isReArmAction(intent.action)) return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            WakeWordService.postReArmPrompt(context)
        } else {
            WakeWordService.start(context)
        }
    }
}

/**
 * The system events that tear the process down and so warrant re-arming the wake word: a
 * reboot, and an app update (the self-targeted variant, not the broadcast-to-all one).
 */
private val RE_ARM_ACTIONS = setOf(Intent.ACTION_BOOT_COMPLETED, Intent.ACTION_MY_PACKAGE_REPLACED)

/**
 * Whether [action] is one of [RE_ARM_ACTIONS]. Pulled out as a pure function so the action
 * matching (the part that is easy to get subtly wrong, e.g. `PACKAGE_REPLACED` vs
 * `MY_PACKAGE_REPLACED`) is unit-tested.
 */
internal fun isReArmAction(action: String?): Boolean = action in RE_ARM_ACTIONS
