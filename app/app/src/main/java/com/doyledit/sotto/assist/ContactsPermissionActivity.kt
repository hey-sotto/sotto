// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.assist

import com.doyledit.sotto.ui.conversation.PermissionKind

/** Asks for `READ_CONTACTS` on behalf of the wake popup (see [PermissionRequestActivity]). */
class ContactsPermissionActivity : PermissionRequestActivity() {
    override val kind = PermissionKind.CONTACTS
}

/** Asks for `CALL_PHONE` on behalf of the wake popup (see [PermissionRequestActivity]). */
class CallPermissionActivity : PermissionRequestActivity() {
    override val kind = PermissionKind.CALL
}
