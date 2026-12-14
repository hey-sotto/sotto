// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.assist

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.result.contract.ActivityResultContracts
import com.doyledit.sotto.tools.ContactsAccessRequests
import com.doyledit.sotto.ui.conversation.AndroidContactsAccessDevice
import com.doyledit.sotto.ui.conversation.CONTACTS
import com.doyledit.sotto.ui.conversation.ContactsAccessPromptState
import com.doyledit.sotto.ui.tools.BlockedGrantStore

/**
 * A translucent screen with no content of its own that asks the system for `READ_CONTACTS` on
 * behalf of the wake popup. The popup's session window (type 2031) cannot request a runtime
 * permission, so the popup launches this with `startAssistantActivity`; the system dialog shows
 * over the popup's app, the answer is recorded the way the conversation screen records it (a
 * "don't ask again" lands in [BlockedGrantStore]). Starting it hides the popup's session, so it
 * reopens the popup once the dialog is answered ([ContactsAccessRequests.answered] tells the new
 * popup to show the outcome).
 */
class ContactsPermissionActivity : ComponentActivity() {
    private lateinit var prompt: ContactsAccessPromptState

    private val launcher =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { allowed ->
            prompt.onResult(allowed)
            finishAnswered()
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prompt =
            ContactsAccessPromptState(
                AndroidContactsAccessDevice(this),
                BlockedGrantStore.forContext(applicationContext),
            )
        // A recreation (rotation under the dialog) gets its answer through the launcher above.
        if (savedInstanceState != null) return
        prompt.launch = { launcher.launch(CONTACTS) }
        prompt.onNeeded()
        // Already held, or the system will not ask: nothing to show.
        if (!prompt.isAsking) finishAnswered()
    }

    private fun finishAnswered() {
        ContactsAccessRequests.answered()
        finish()
        // No popup to read the flag (the assistant is not bound): drop it so a later, unrelated
        // wake does not show a stale banner.
        if (!SottoVoiceInteractionService.showSession()) ContactsAccessRequests.takeReturned()
    }
}
