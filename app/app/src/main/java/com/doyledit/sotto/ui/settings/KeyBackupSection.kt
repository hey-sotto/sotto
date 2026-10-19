// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

import android.content.Context
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.doyledit.sotto.storekey.ExportFailure
import com.doyledit.sotto.storekey.RestoreFailure
import com.doyledit.sotto.storekey.VaultStoreKeyBackup

// The key-backup UI (issue #371): the Settings section, plus the file and passphrase host that
// onboarding's restore step reuses. The controller owns every decision; this file owns only the
// two things that need a live Android screen, the Storage Access Framework round trips and the
// passphrase dialog.

/** What the create-document dialog is told the backup is: opaque bytes, not a document. */
private const val BACKUP_MIME = "application/octet-stream"

/**
 * The largest file this will read as a backup. An envelope is a couple of hundred bytes; the cap
 * is what stops a mistakenly picked video from being pulled into memory as a passphrase attempt.
 */
private const val MAX_BACKUP_BYTES = 8 * 1024

/**
 * The "Store key" section: back the key up to a passphrase-sealed file, or restore it from one.
 *
 * This exists because the phone is the sole durable custodian of the store-encryption key. The
 * Mac holds it in RAM only, so without a backup a reinstall or a lost phone orphans the Mac's
 * encrypted store permanently.
 *
 * Arguments:
 *     controller: The flow's state holder.
 */
@Composable
internal fun KeyBackupSection(controller: KeyBackupController) {
    val state by controller.state.collectAsStateWithLifecycle()
    KeyBackupHost(controller)
    SectionCard("Store key") {
        Text(
            "This phone holds the only lasting copy of the key that unlocks your Mac's encrypted " +
                "store. Back it up so a reinstall or a new phone does not lock you out. The file " +
                "is sealed with a passphrase you choose, and the key is never written in the clear.",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            OutlinedButton(onClick = controller::startExport) { Text("Back up key") }
            OutlinedButton(onClick = controller::startRestore) { Text("Restore key") }
        }
        state.notice?.let { KeyBackupNoticeText(it) }
    }
}

/**
 * Report a finished backup or restore, in the success color or the error color.
 *
 * Arguments:
 *     notice: The outcome to report.
 */
@Composable
internal fun KeyBackupNoticeText(notice: KeyBackupNotice) {
    Text(
        noticeText(notice),
        style = MaterialTheme.typography.bodySmall,
        color =
            if (notice == KeyBackupNotice.EXPORTED || notice == KeyBackupNotice.RESTORED) {
                MaterialTheme.colorScheme.primary
            } else {
                MaterialTheme.colorScheme.error
            },
    )
}

/**
 * The screen half of [KeyBackupController]: carries out its file effects through the Storage
 * Access Framework and shows its passphrase prompt. It draws nothing until the controller asks
 * for a file or opens a prompt, so a screen hosts it once and keeps its own buttons.
 *
 * Arguments:
 *     controller: The flow's state holder.
 */
@Composable
internal fun KeyBackupHost(controller: KeyBackupController) {
    val state by controller.state.collectAsStateWithLifecycle()
    val context = LocalContext.current
    // The sealed envelope waits here between the effect and the picker's callback: the create
    // document contract carries a file name out and a location back, never the contents. It is
    // saveable because the launcher is: the system picker is another task, so the app can be
    // recreated (a rotation, or the OS reclaiming it) before the result comes back, and a
    // forgotten envelope would report a failed backup while leaving an empty file behind. What
    // is held is the passphrase-sealed envelope, never the raw key, and it is the same artifact
    // that is about to be written to storage the user chose.
    var pending by rememberSaveable { mutableStateOf<String?>(null) }
    val save =
        rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument(BACKUP_MIME)) { uri ->
            val content = pending
            pending = null
            controller.onSaveResult(uri != null && content != null && writeBackup(context, uri, content))
        }
    val pick =
        rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
            controller.onFileChosen(uri?.let { readBackup(context, it) })
        }
    LaunchedEffect(controller) {
        controller.effects.collect { effect ->
            when (effect) {
                is KeyBackupEffect.SaveFile -> {
                    pending = effect.content
                    save.launch(effect.fileName)
                }

                // Any type: some providers hand a custom extension an unexpected MIME type, and
                // a filter that hides the user's own backup is worse than one that shows too much.
                KeyBackupEffect.PickFile -> pick.launch(arrayOf("*/*"))
            }
        }
    }
    KeyBackupDialog(
        prompt = state.prompt,
        onPassphrase = controller::onPassphraseChange,
        onConfirmation = controller::onConfirmationChange,
        onSubmit = controller::submit,
        onDismiss = controller::dismiss,
    )
}

/**
 * The passphrase prompt for both directions of the flow.
 *
 * Arguments:
 *     prompt: The open prompt, or null to show nothing.
 *     onPassphrase: The passphrase field changed.
 *     onConfirmation: The confirmation field changed (export only).
 *     onSubmit: Run the prompted action.
 *     onDismiss: Close, changing nothing.
 */
@Composable
private fun KeyBackupDialog(
    prompt: KeyBackupPrompt?,
    onPassphrase: (String) -> Unit,
    onConfirmation: (String) -> Unit,
    onSubmit: () -> Unit,
    onDismiss: () -> Unit,
) {
    if (prompt == null) return
    val exporting = prompt.mode == KeyBackupMode.EXPORT
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(if (exporting) "Back up your store key" else "Restore your store key") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(
                    if (exporting) {
                        "Choose a passphrase of at least ${VaultStoreKeyBackup.MIN_PASSPHRASE_LEN} " +
                            "characters. It is the only way to open the file, and it cannot be reset."
                    } else {
                        "Enter the passphrase this backup was sealed with. Restoring replaces the " +
                            "key on this phone, so anything your Mac sealed with a different key " +
                            "stays unreadable."
                    },
                    style = MaterialTheme.typography.bodyMedium,
                )
                OutlinedTextField(
                    value = prompt.passphrase,
                    onValueChange = onPassphrase,
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                    enabled = !prompt.busy,
                    label = { Text("Passphrase") },
                    visualTransformation = PasswordVisualTransformation(),
                    isError = prompt.problem != null,
                )
                if (exporting) {
                    OutlinedTextField(
                        value = prompt.confirmation,
                        onValueChange = onConfirmation,
                        modifier = Modifier.fillMaxWidth(),
                        singleLine = true,
                        enabled = !prompt.busy,
                        label = { Text("Confirm passphrase") },
                        visualTransformation = PasswordVisualTransformation(),
                        isError = prompt.problem != null,
                    )
                }
                prompt.problem?.let {
                    Text(
                        problemText(it),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.error,
                    )
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onSubmit, enabled = !prompt.busy) {
                Text(if (exporting) "Back up" else "Restore")
            }
        },
        // Cancel stays live while an attempt runs: the controller cancels the work, and a
        // disabled Cancel next to a dismissible dialog scrim would only be inconsistent.
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

private fun noticeText(notice: KeyBackupNotice): String =
    when (notice) {
        KeyBackupNotice.EXPORTED -> "Backed up. Keep the file and its passphrase somewhere you will still have both."
        KeyBackupNotice.SAVE_FAILED -> "The file could not be written, so nothing was backed up."
        KeyBackupNotice.UNREADABLE_FILE -> "That file could not be read."
        // The phone only sends the key to a locked Mac (StoreKeyDeliverer), and the Mac does not
        // yet notice a wrong key (#372). A Mac already unlocked under another key keeps it until
        // it locks, so the notice has to say how to make the restore take effect.
        KeyBackupNotice.RESTORED ->
            "Restored. Your Mac picks up this key the next time it is locked and you use Sotto. " +
                "If it is unlocked right now, choose Lock now in Sotto's menu bar on the Mac."
    }

private fun problemText(problem: KeyBackupProblem): String =
    when (problem) {
        is KeyBackupProblem.Export ->
            when (problem.reason) {
                ExportFailure.PASSPHRASE_TOO_SHORT ->
                    "Use at least ${VaultStoreKeyBackup.MIN_PASSPHRASE_LEN} characters."

                ExportFailure.PASSPHRASE_MISMATCH -> "The two passphrases do not match."
                ExportFailure.KEY_UNAVAILABLE -> "This phone's store key could not be read."
            }

        is KeyBackupProblem.Restore ->
            when (problem.reason) {
                RestoreFailure.NOT_A_BACKUP -> "That file is not a Sotto store-key backup."
                RestoreFailure.UNSUPPORTED_VERSION -> "That backup was written by a newer version of Sotto."
                RestoreFailure.WRONG_PASSPHRASE -> "Wrong passphrase, or the file has been altered."
                RestoreFailure.NOT_A_STORE_KEY -> "That file did not contain a store key."
                RestoreFailure.NOT_INSTALLED -> "The key could not be saved on this phone."
            }
    }

// Thin by design: everything that decides anything lives in the controller and the backup seam.

private fun writeBackup(
    context: Context,
    uri: Uri,
    content: String,
): Boolean =
    runCatching {
        // "wt" truncates: re-picking an existing backup file must not leave the tail of the
        // previous envelope behind it.
        val stream = checkNotNull(context.contentResolver.openOutputStream(uri, "wt"))
        stream.use { it.write(content.toByteArray(Charsets.US_ASCII)) }
    }.isSuccess

private fun readBackup(
    context: Context,
    uri: Uri,
): String? =
    runCatching {
        context.contentResolver.openInputStream(uri)?.use { stream ->
            val buffer = ByteArray(MAX_BACKUP_BYTES)
            var read = 0
            while (read < buffer.size) {
                val n = stream.read(buffer, read, buffer.size - read)
                if (n < 0) break
                read += n
            }
            // A file that fills the cap is not one of ours, and truncating it would turn a
            // wrong-file mistake into a confusing "wrong passphrase".
            if (read == buffer.size) null else String(buffer, 0, read, Charsets.US_ASCII)
        }
    }.getOrNull()
