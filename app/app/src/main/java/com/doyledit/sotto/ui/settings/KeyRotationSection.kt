// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.R
import com.doyledit.sotto.storekey.KEY_MISMATCH_MESSAGE
import com.doyledit.sotto.storekey.RotationOutcome
import com.doyledit.sotto.storekey.RotationStatus
import com.doyledit.sotto.ui.a11y.announces
import com.doyledit.sotto.ui.a11y.decorative

// The "Rotate store key" row of the Store key section (issue #468), and its confirmation dialog.
// Every decision lives in KeyRotationController and SettingsViewModel; this file only draws them.

/**
 * The rotate-key row: what it does, the button, progress while it runs, and the last result.
 *
 * Arguments:
 *     status: The rotation's state.
 *     keyMismatch: The Mac refused this phone's key (the #372 hold), so a rotation would only fail.
 *     onRotate: Opens the confirmation dialog.
 *     onBackUp: Starts the key backup, offered while the new key is not yet backed up.
 *     onDismissResult: Hides the last result.
 */
@Composable
internal fun KeyRotationRows(
    status: RotationStatus,
    keyMismatch: Boolean,
    onRotate: () -> Unit,
    onBackUp: () -> Unit,
    onDismissResult: () -> Unit,
) {
    Text(
        "Rotate the key your Mac's store is encrypted with. Use it if you think the old key " +
            "leaked. Your Mac re-encrypts everything under a new key.",
        style = MaterialTheme.typography.bodyMedium,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
    RotationButtons(status, keyMismatch, onRotate, onBackUp)
    if (status.inFlight) {
        val text = "Your Mac is re-encrypting its store. Chat is unavailable for a few seconds."
        LinearProgressIndicator(modifier = Modifier.fillMaxWidth().decorative())
        Text(
            text,
            modifier = Modifier.announces(text),
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
    status.outcome?.let { outcome ->
        val text = if (outcome == RotationOutcome.Rotated) backupText(backupLine(status)) else outcomeText(outcome)
        val good = outcome == RotationOutcome.Rotated
        Text(
            text,
            modifier = Modifier.announces(text),
            style = MaterialTheme.typography.bodySmall,
            color = if (good) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.error,
        )
        TextButton(onClick = onDismissResult) { Text("Dismiss") }
    }
    RotationNotes(status)
}

@Composable
private fun RotationButtons(
    status: RotationStatus,
    keyMismatch: Boolean,
    onRotate: () -> Unit,
    onBackUp: () -> Unit,
) {
    Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        OutlinedButton(onClick = onRotate, enabled = status.rotateAllowed && !keyMismatch) {
            Text(
                when {
                    status.inFlight -> "Rotating"
                    status.finishing -> "Finishing"
                    else -> "Rotate store key"
                },
            )
        }
        if (status.backupOwed && !status.inFlight && !status.unresolved) {
            OutlinedButton(onClick = onBackUp) { Text("Back up new key") }
        }
    }
}

@Composable
private fun RotationNotes(status: RotationStatus) {
    val hold = holdTextRes(status)
    val outcomeShowsIt = status.outcome == RotationOutcome.BackupOwed || status.outcome == RotationOutcome.ConfirmOwed
    if (hold != null && !status.inFlight && !outcomeShowsIt) {
        Text(
            stringResource(hold),
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
    if (backupLine(status) == BackupLine.BACK_UP_NOW && status.outcome != RotationOutcome.Rotated) {
        Text(
            backupText(BackupLine.BACK_UP_NOW),
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.error,
        )
    }
    if (status.copyNotDeleted) {
        Text(
            "Your Mac could not delete its copy of the database from before the rotation. Remove " +
                "the file ending in .pre-rotation next to the store by hand.",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.error,
        )
    }
    unresolvedNote(status)?.let { note ->
        Text(
            note,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

/**
 * The confirmation before a rotation: what it does and what it costs, with Rotate and Cancel.
 *
 * Arguments:
 *     visible: Whether the dialog is open.
 *     onRotate: The owner confirmed.
 *     onCancel: The owner backed out; nothing was sent.
 */
@Composable
internal fun KeyRotationDialog(
    visible: Boolean,
    onRotate: () -> Unit,
    onCancel: () -> Unit,
) {
    if (!visible) return
    AlertDialog(
        onDismissRequest = onCancel,
        title = { Text("Rotate the store key?") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(
                    "Your Mac re-encrypts everything it has stored under a new key. This takes a " +
                        "few seconds, and chat is briefly unavailable.",
                    style = MaterialTheme.typography.bodyMedium,
                )
                Text(
                    "Right after, you must back up the new key. Until you do, a lost phone means " +
                        "your Mac's data cannot be opened.",
                    style = MaterialTheme.typography.bodyMedium,
                )
            }
        },
        confirmButton = { TextButton(onClick = onRotate) { Text("Rotate") } },
        dismissButton = { TextButton(onClick = onCancel) { Text("Cancel") } },
    )
}

/** What the line under a finished rotation says about the backup of the new key. */
internal enum class BackupLine { NONE, BACK_UP_NOW, BACKED_UP }

/**
 * The backup line for the status: ask for the backup only while one is owed and the key is
 * settled, say it is done once it is, and say nothing while the key is still being settled.
 */
internal fun backupLine(status: RotationStatus): BackupLine =
    when {
        status.unresolved -> BackupLine.NONE
        status.backupOwed -> BackupLine.BACK_UP_NOW
        status.outcome == RotationOutcome.Rotated -> BackupLine.BACKED_UP
        else -> BackupLine.NONE
    }

@Composable
private fun backupText(line: BackupLine): String =
    when (line) {
        BackupLine.BACK_UP_NOW -> stringResource(R.string.rotation_back_up_now)
        BackupLine.BACKED_UP -> stringResource(R.string.rotation_backed_up)
        BackupLine.NONE -> ""
    }

/** The note for a held rotation: the backup when it is owed, else the Mac's old copy; null when not held. */
internal fun holdTextRes(status: RotationStatus): Int? =
    when {
        status.backupOwed -> R.string.rotation_back_up_first
        status.confirmOwed -> R.string.rotation_confirm_first
        else -> null
    }

/** What explains an unsettled rotation, or null when there is nothing to explain. */
internal fun unresolvedNote(status: RotationStatus): String? =
    when {
        status.keyStoreUnreadable -> UNREADABLE
        status.unresolved && status.outcome != RotationOutcome.Unresolved -> UNRESOLVED
        else -> null
    }

// True paired or not: unpairing keeps the pending key, and the check waits for the same Mac.
internal const val UNRESOLVED =
    "A rotation did not finish cleanly, so it is not known which key your Mac holds. This phone " +
        "keeps both keys and checks again once it is paired with the same Mac and that Mac is " +
        "unlocked. Backing up the key is off until then. Erase also clears it."

internal const val UNREADABLE =
    "This phone's key store could not be read, so it is not known whether a rotation is " +
        "unsettled. Backing up the key is off until it can be read."

@Composable
private fun outcomeText(outcome: RotationOutcome): String =
    when (outcome) {
        RotationOutcome.Rotated -> ""
        is RotationOutcome.RolledBack ->
            "The rotation failed and was rolled back. Your old key still works." +
                (outcome.detail?.let { " Your Mac said: $it" } ?: "")
        RotationOutcome.EncryptionDisabled -> "Your Mac's store is not encrypted, so there is no key to rotate."
        RotationOutcome.OldKeyRefused -> KEY_MISMATCH_MESSAGE
        RotationOutcome.TryAgain -> "Your Mac is busy. Try again in a moment."
        RotationOutcome.MacLocked -> "Your Mac is locked. Unlock it, then try again."
        RotationOutcome.MacUnreachable -> "Your Mac could not be reached. Nothing was changed."
        RotationOutcome.MismatchHeld -> "Your Mac refused this phone's key. Fix that before rotating."
        RotationOutcome.Unresolved ->
            "Your Mac did not answer, so it is not known whether the rotation finished. This phone " +
                "keeps both keys and checks again when you open Settings or your Mac unlocks."
        RotationOutcome.VaultFailed -> "This phone's key store could not be read. Nothing was changed."
        RotationOutcome.PromoteFailed,
        RotationOutcome.OtherMacPending,
        RotationOutcome.BackupOwed,
        RotationOutcome.ConfirmOwed,
        RotationOutcome.NotPaired,
        -> pendingText(outcome)
    }

@Composable
private fun pendingText(outcome: RotationOutcome): String =
    when (outcome) {
        RotationOutcome.PromoteFailed ->
            "Your Mac rotated its key, but this phone could not switch to the new one. The new key " +
                "is kept and this phone tries again when you open Settings or your Mac unlocks. " +
                "Erase, unpair and restore stay available."
        RotationOutcome.NotPaired -> "Pair a Mac first."
        RotationOutcome.BackupOwed -> stringResource(R.string.rotation_back_up_first)
        RotationOutcome.ConfirmOwed -> stringResource(R.string.rotation_confirm_first)
        else -> "An unfinished rotation belongs to a different Mac. Pair that Mac again to finish it."
    }
