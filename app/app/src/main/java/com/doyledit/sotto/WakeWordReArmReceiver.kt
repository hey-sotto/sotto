// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/**
 * Re-arms the hotword loop after the process is torn down by something other than the user:
 * an app update ([Intent.ACTION_MY_PACKAGE_REPLACED]) or a device reboot
 * ([Intent.ACTION_BOOT_COMPLETED]). The [WakeWordService] is `START_NOT_STICKY` and the
 * process does not survive either event, so without this the wake word stays dead until the
 * user next opens the app (which is the only other place [WakeWordService.start] is called).
 *
 * The receiver just forwards to [WakeWordService.start], which is a no-op unless the wake word
 * is on and the microphone is granted ([WakeWord.isArmed]), and which swallows the platform's
 * background-start refusal. That refusal matters here: starting a `microphone`-type foreground
 * service from a background broadcast is restricted on modern Android, so this fully re-arms
 * only where Sotto is exempt (it holds the assistant role, issue #289); otherwise it is a
 * best-effort attempt that the next foreground launch completes.
 */
class WakeWordReArmReceiver : BroadcastReceiver() {
    override fun onReceive(
        context: Context,
        intent: Intent,
    ) {
        if (isReArmAction(intent.action)) {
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
