// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

/** The restore prompt's text; [backupOwed] adds [RESTORE_OWED_WARNING]. */
internal fun restoreConfirmBody(backupOwed: Boolean): String =
    "Enter the passphrase this backup was sealed with. Restoring replaces the key on this phone, " +
        "so anything your Mac sealed with a different key stays unreadable." +
        if (backupOwed) " $RESTORE_OWED_WARNING" else ""

/** Added while the new key of a rotation has no backup yet. */
internal const val RESTORE_OWED_WARNING =
    "The key on this phone is the only copy of the new key, so restoring an older backup erases it " +
        "and your Mac will refuse the restored key."
