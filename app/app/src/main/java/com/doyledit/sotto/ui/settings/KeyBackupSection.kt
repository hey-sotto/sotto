// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

import android.content.ActivityNotFoundException
import android.content.Context
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.ActivityResultLauncher
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.autofill.ContentType
import androidx.compose.ui.platform.LocalAutofillManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentType
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.storekey.ExportFailure
import com.doyledit.sotto.storekey.KEY_MISMATCH_MESSAGE
import com.doyledit.sotto.storekey.RestoreFailure
import com.doyledit.sotto.storekey.RotationStatus
import com.doyledit.sotto.storekey.VaultStoreKeyBackup
import com.doyledit.sotto.ui.a11y.announces
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

// The key-backup UI (issue #371): the Settings section, plus the file actions and passphrase
// dialog that onboarding's restore step reuses. The controller owns every decision and reaches
// these only through the owning ViewModel's state and effects; this file owns only the two things
// that need a live Android screen, the Storage Access Framework round trips and the dialog.

/** What the create-document dialog is told the backup is: opaque bytes, not a document. */
private const val BACKUP_MIME = "application/octet-stream"

/**
 * The largest file this will read as a backup. An envelope is a couple of hundred bytes; the cap
 * is what stops a mistakenly picked video from being pulled into memory as a passphrase attempt.
 */
private const val MAX_BACKUP_BYTES = 8 * 1024

/**
 * The passphrase fields' keyboard: a password field, so the IME neither suggests, autocorrects,
 * nor learns what is typed into its dictionary. The visual mask alone does none of that.
 */
private val PASSPHRASE_KEYBOARD = KeyboardOptions(keyboardType = KeyboardType.Password, autoCorrectEnabled = false)

/**
 * The "Store key" section: back the key up to a passphrase-sealed file, or restore it from one.
 *
 * This exists because the phone is the sole durable custodian of the store-encryption key. The
 * Mac holds it in RAM only, so without a backup a reinstall or a lost phone orphans the Mac's
 * encrypted store permanently.
 *
 * Arguments:
 *     state: The flow's state, as folded into the screen's UiState.
 *     onIntent: Sends a user action to the owning ViewModel.
 *     keyMismatch: True when the Mac refused this phone's key as not matching its data.
 *     keyRetry: How the last Retry went, or null before one.
 *     onRetryKeyDelivery: Clears the mismatch and offers the key to the Mac again.
 *     rotation: The store-key rotation's state, drawn below the backup actions.
 *     onRotate: Opens the rotate-key confirmation.
 *     onDismissRotationResult: Hides the last rotation result.
 */
@Suppress("LongParameterList") // a Compose section: state plus one callback per action
@Composable
internal fun KeyBackupSection(
    state: KeyBackupUiState,
    onIntent: (KeyBackupIntent) -> Unit,
    keyMismatch: Boolean = false,
    keyRetry: KeyRetryStatus? = null,
    onRetryKeyDelivery: () -> Unit = {},
    rotation: RotationStatus = RotationStatus(),
    onRotate: () -> Unit = {},
    onDismissRotationResult: () -> Unit = {},
) {
    SectionCard("Store key") {
        // Kept up while a Retry runs, so the message does not blink out and back.
        if (keyMismatch || keyRetry == KeyRetryStatus.SENDING) {
            Text(
                KEY_MISMATCH_MESSAGE,
                modifier = Modifier.announces(KEY_MISMATCH_MESSAGE),
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.error,
            )
            // Restore is the "Restore key" button below, the one existing restore action.
            OutlinedButton(onClick = onRetryKeyDelivery, enabled = keyRetry != KeyRetryStatus.SENDING) {
                Text(if (keyRetry == KeyRetryStatus.SENDING) "Sending" else "Retry")
            }
        }
        keyRetry?.let { status ->
            val text =
                when (status) {
                    KeyRetryStatus.SENDING -> "Sending the key to your Mac."
                    KeyRetryStatus.UNLOCKED -> "Your Mac accepted the key."
                    KeyRetryStatus.ALREADY_UNLOCKED -> "Your Mac is already unlocked."
                    KeyRetryStatus.NOT_REACHABLE -> "Your Mac could not be reached, so nothing was checked."
                    KeyRetryStatus.FAILED -> "The key could not be sent. Try again."
                    KeyRetryStatus.STILL_MISMATCHED -> "Your Mac refused the key again."
                }
            Text(
                text,
                modifier = Modifier.announces(text),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Text(
            "This phone holds the only lasting copy of the key that unlocks your Mac's encrypted " +
                "store. Back it up so a reinstall or a new phone does not lock you out. The file " +
                "is sealed with a passphrase you choose, and the key is never written in the clear.",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            // Not while a rotation is unsettled: the active key may no longer open the Mac's store.
            OutlinedButton(
                onClick = { onIntent(KeyBackupIntent.StartExport) },
                enabled = !rotation.inFlight && !rotation.unresolved,
            ) { Text("Back up key") }
            OutlinedButton(
                onClick = { onIntent(KeyBackupIntent.StartRestore) },
                enabled = !rotation.destructiveBlocked,
            ) { Text("Restore key") }
        }
        state.notice?.let { KeyBackupNoticeText(it) }
        KeyRotationRows(
            status = rotation,
            keyMismatch = keyMismatch,
            onRotate = onRotate,
            onBackUp = { onIntent(KeyBackupIntent.StartExport) },
            onDismissResult = onDismissRotationResult,
        )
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
    val text = noticeText(notice)
    Text(
        text,
        // Announced: it lands after an asynchronous attempt, with the reader's focus elsewhere.
        modifier = Modifier.announces(text),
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
 * The key-backup file actions a screen carries out, through the Storage Access Framework. The
 * screen's single effect collector hands each forwarded [KeyBackupEffect] to [handle]; the results
 * come back to the ViewModel as intents.
 *
 * Arguments:
 *     pending: The sealed envelope waiting for the create-document result.
 *     save: The create-document launcher.
 *     pick: The open-document launcher.
 *     report: Where a launch that could not start is reported.
 */
internal class KeyBackupFiles(
    private val pending: MutableState<String?>,
    private val save: ActivityResultLauncher<String>,
    private val pick: ActivityResultLauncher<Array<String>>,
    private val report: (KeyBackupIntent) -> Unit,
) {
    /**
     * Run one file action.
     *
     * A phone with no document picker to take the request (a managed profile can disable it)
     * makes the launch throw. That is reported as [KeyBackupIntent.NoFilePicker] rather than left
     * to crash the screen's effect collector, and with it the app.
     *
     * Arguments:
     *     effect: The save or pick the controller asked for.
     */
    fun handle(effect: KeyBackupEffect) {
        when (effect) {
            is KeyBackupEffect.SaveFile -> {
                pending.value = effect.content
                if (!launched { save.launch(effect.fileName) }) {
                    pending.value = null
                    report(KeyBackupIntent.NoFilePicker)
                }
            }

            // Any type: some providers hand a custom extension an unexpected MIME type, and
            // a filter that hides the user's own backup is worse than one that shows too much.
            KeyBackupEffect.PickFile ->
                if (!launched { pick.launch(arrayOf("*/*")) }) report(KeyBackupIntent.NoFilePicker)
        }
    }

    private fun launched(launch: () -> Unit): Boolean =
        try {
            launch()
            true
        } catch (_: ActivityNotFoundException) {
            false
        }
}

/**
 * Register the key-backup file launchers for this screen. It draws nothing.
 *
 * Arguments:
 *     onIntent: Where the read file and the write's outcome are reported.
 */
@Composable
internal fun rememberKeyBackupFiles(onIntent: (KeyBackupIntent) -> Unit): KeyBackupFiles {
    val context = LocalContext.current
    val report by rememberUpdatedState(onIntent)
    // The sealed envelope waits here between the effect and the picker's callback: the create
    // document contract carries a file name out and a location back, never the contents. It is
    // saveable because the launcher is: the system picker is another task, so the app can be
    // recreated (a rotation, or the OS reclaiming it) before the result comes back, and a
    // forgotten envelope would report a failed backup while leaving an empty file behind. What
    // is held is the passphrase-sealed envelope, never the raw key, and it is the same artifact
    // that is about to be written to storage the user chose.
    val pending = rememberSaveable { mutableStateOf<String?>(null) }
    // The provider behind a picked URI may be a network-backed cloud folder, so the read and the
    // write run off the main thread rather than inside the result callback.
    val io = rememberCoroutineScope()
    val save =
        rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument(BACKUP_MIME)) { uri ->
            val content = pending.value
            pending.value = null
            // Backing out of the save dialog wrote nothing and failed at nothing, so it reports
            // nothing: "could not be written" would be a false alarm.
            if (uri == null) return@rememberLauncherForActivityResult
            io.launch {
                val saved = content != null && withContext(Dispatchers.IO) { writeBackup(context, uri, content) }
                report(KeyBackupIntent.SaveResult(saved))
            }
        }
    val pick =
        rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
            // Backing out of the picker chose no file, so there is no unreadable file to report.
            if (uri == null) return@rememberLauncherForActivityResult
            io.launch {
                report(KeyBackupIntent.FileChosen(withContext(Dispatchers.IO) { readBackup(context, uri) }))
            }
        }
    return remember(pending, save, pick) { KeyBackupFiles(pending, save, pick) { report(it) } }
}

/**
 * The passphrase prompt for both directions of the flow.
 *
 * Arguments:
 *     prompt: The open prompt, or null to show nothing.
 *     onIntent: Sends a user action to the owning ViewModel.
 */
@Composable
internal fun KeyBackupDialog(
    prompt: KeyBackupPrompt?,
    onIntent: (KeyBackupIntent) -> Unit,
) {
    if (prompt == null) return
    val exporting = prompt.mode == KeyBackupMode.EXPORT
    val dismiss = dismissWithoutAutofillSave(onIntent)
    AlertDialog(
        onDismissRequest = dismiss,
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
                // A password manager is a good place to keep this passphrase, so each field tells
                // autofill what it holds. A backup offers to save a new one, and a restore offers
                // to fill the saved one.
                val autofill = if (exporting) ContentType.NewPassword else ContentType.Password
                PassphraseField(
                    "Passphrase",
                    prompt.passphrase,
                    { onIntent(KeyBackupIntent.PassphraseChanged(it)) },
                    prompt,
                    autofill,
                )
                if (exporting) {
                    PassphraseField(
                        "Confirm passphrase",
                        prompt.confirmation,
                        { onIntent(KeyBackupIntent.ConfirmationChanged(it)) },
                        prompt,
                        autofill,
                    )
                }
                prompt.problem?.let {
                    val text = problemText(it)
                    Text(
                        text,
                        modifier = Modifier.announces(text),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.error,
                    )
                }
            }
        },
        confirmButton = {
            TextButton(onClick = { onIntent(KeyBackupIntent.Submit) }, enabled = !prompt.busy) {
                Text(if (exporting) "Back up" else "Restore")
            }
        },
        // Cancel stays live while an attempt runs: the controller cancels the work, and a
        // disabled Cancel next to a dismissible dialog scrim would only be inconsistent.
        dismissButton = { TextButton(onClick = dismiss) { Text("Cancel") } },
    )
}

/**
 * Close the prompt without a password manager offering to save what was typed.
 *
 * Android offers to save a password field's value whenever its autofill session ends, so backing
 * out cancels the session first. Otherwise a password manager offers to keep a passphrase that was
 * abandoned or, on a restore, just refused. A backup or restore that goes through still ends the
 * session normally and offers the save.
 *
 * Arguments:
 *     onIntent: Sends the dismiss to the owning ViewModel.
 */
@Composable
private fun dismissWithoutAutofillSave(onIntent: (KeyBackupIntent) -> Unit): () -> Unit {
    val autofillManager = LocalAutofillManager.current
    return {
        autofillManager?.cancel()
        onIntent(KeyBackupIntent.Dismiss)
    }
}

/**
 * One masked passphrase field, disabled while an attempt runs and marked when it was refused.
 *
 * Arguments:
 *     label: The field's label.
 *     value: The text as typed.
 *     onValueChange: The text changed.
 *     prompt: The prompt the field belongs to, for its busy and refused states.
 *     autofill: What the field holds, as an autofill service should treat it.
 */
@Composable
private fun PassphraseField(
    label: String,
    value: String,
    onValueChange: (String) -> Unit,
    prompt: KeyBackupPrompt,
    autofill: ContentType,
) {
    OutlinedTextField(
        value = value,
        onValueChange = onValueChange,
        modifier = Modifier.fillMaxWidth().semantics { contentType = autofill },
        singleLine = true,
        enabled = !prompt.busy,
        label = { Text(label) },
        visualTransformation = PasswordVisualTransformation(),
        keyboardOptions = PASSPHRASE_KEYBOARD,
        isError = prompt.problem != null,
    )
}

private fun noticeText(notice: KeyBackupNotice): String =
    when (notice) {
        KeyBackupNotice.EXPORTED -> "Backed up. Keep the file and its passphrase somewhere you will still have both."
        KeyBackupNotice.SAVE_FAILED -> "The file could not be written, so nothing was backed up."
        KeyBackupNotice.UNREADABLE_FILE -> "That file could not be read."
        KeyBackupNotice.NO_FILE_PICKER -> "This phone has no file picker, so there is nowhere to save or open a backup."
        // The phone only sends the key to a locked Mac (StoreKeyDeliverer). A Mac already
        // unlocked under another key keeps it until it locks, so the notice has to say how to
        // make the restore take effect.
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
        // previous envelope behind it. Not every provider accepts "wt", and one that refuses it
        // still takes "w" on the fresh document the create dialog just made, so a refusal falls
        // back rather than reporting a location that would have worked as unwritable.
        val resolver = context.contentResolver
        val stream =
            runCatching { resolver.openOutputStream(uri, "wt") }
                .recoverCatching { resolver.openOutputStream(uri, "w") }
                .getOrThrow()
        checkNotNull(stream).use { it.write(content.toByteArray(Charsets.US_ASCII)) }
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
