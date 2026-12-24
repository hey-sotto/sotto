// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.assist

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.result.contract.ActivityResultContracts
import com.doyledit.sotto.ui.conversation.AndroidPermissionDevice
import com.doyledit.sotto.ui.conversation.PermissionKind
import com.doyledit.sotto.ui.conversation.PermissionPromptState
import com.doyledit.sotto.ui.tools.BlockedGrantStore

/**
 * A translucent screen with no content of its own that asks the system for one runtime permission
 * ([kind]) on behalf of the wake popup. The popup's session window (type 2031) cannot request a runtime
 * permission, so the popup launches this with `startAssistantActivity`; the system dialog shows
 * over the popup's app, the answer is recorded the way the conversation screen records it (a
 * "don't ask again" lands in [BlockedGrantStore]). Starting it hides the popup's session, so it
 * reopens the popup once the dialog is answered (`PermissionRequestSignal.answered` tells the new popup to
 * show the outcome).
 */
abstract class PermissionRequestActivity : ComponentActivity() {
    /** The permission this screen asks for. */
    protected abstract val kind: PermissionKind

    private lateinit var prompt: PermissionPromptState

    private val launcher =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { allowed ->
            prompt.onResult(allowed)
            finishAnswered()
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prompt =
            PermissionPromptState(
                AndroidPermissionDevice(this, kind.permission),
                BlockedGrantStore.forContext(applicationContext),
                kind,
            )
        // A recreation (rotation under the dialog) gets its answer through the launcher above.
        if (savedInstanceState != null) return
        prompt.launch = { launcher.launch(kind.permission) }
        prompt.onNeeded()
        // Already held, or the system will not ask: nothing to show.
        if (!prompt.isAsking) finishAnswered()
    }

    private fun finishAnswered() {
        kind.requests.answered()
        finish()
        // No popup to read the flag (the assistant is not bound): drop it so a later, unrelated
        // wake does not show a stale banner.
        if (!SottoVoiceInteractionService.showSession()) kind.requests.takeReturned()
    }
}
