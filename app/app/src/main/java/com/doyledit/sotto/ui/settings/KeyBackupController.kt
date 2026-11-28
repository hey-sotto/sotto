// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

import com.doyledit.sotto.storekey.ExportFailure
import com.doyledit.sotto.storekey.ExportResult
import com.doyledit.sotto.storekey.RestoreFailure
import com.doyledit.sotto.storekey.RestoreResult
import com.doyledit.sotto.storekey.StoreKeyBackup
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.launch

/** Which half of the backup flow the passphrase prompt is serving. */
enum class KeyBackupMode {
    /** Seal the store key into a file the user chooses a location for. */
    EXPORT,

    /** Open a file the user picked and install the key it holds. */
    RESTORE,
}

/** Why the last attempt was refused, kept on the prompt so the user can correct it in place. */
sealed interface KeyBackupProblem {
    /**
     * A backup could not be produced.
     *
     * Arguments:
     *     reason: The refusal from the backup seam.
     */
    data class Export(val reason: ExportFailure) : KeyBackupProblem

    /**
     * A restore could not be completed.
     *
     * Arguments:
     *     reason: The refusal from the backup seam.
     */
    data class Restore(val reason: RestoreFailure) : KeyBackupProblem
}

/** A finished outcome the section reports once, outside the prompt. */
enum class KeyBackupNotice {
    /** The screen wrote the file and the key is now backed up. */
    EXPORTED,

    /** The key was sealed but the chosen location could not be written. */
    SAVE_FAILED,

    /** The picked file could not be read at all, so nothing was attempted. */
    UNREADABLE_FILE,

    /** The phone had no document picker to save or open a file with, so nothing was attempted. */
    NO_FILE_PICKER,

    /** The key from the file is now this phone's key. */
    RESTORED,
}

/**
 * The passphrase prompt.
 *
 * Arguments:
 *     mode: Whether submitting seals a file or opens one.
 *     passphrase: The passphrase as typed.
 *     confirmation: The second copy, used only when exporting.
 *     envelope: The picked file's contents when restoring, kept across a wrong-passphrase retry
 *         so a second try needs no second trip through the file picker.
 *     problem: Why the last submit was refused, or null.
 *     busy: True while an attempt is running, so the dialog can disable its button.
 */
data class KeyBackupPrompt(
    val mode: KeyBackupMode,
    val passphrase: String = "",
    val confirmation: String = "",
    val envelope: String? = null,
    val problem: KeyBackupProblem? = null,
    val busy: Boolean = false,
) {
    // The generated toString would print the passphrase in the clear into any log, crash report,
    // or assertion message that ever renders this state.
    override fun toString(): String =
        "KeyBackupPrompt(mode=$mode, passphrase=<redacted>, confirmation=<redacted>, " +
            "envelope=${if (envelope == null) "null" else "<${envelope.length} chars>"}, " +
            "problem=$problem, busy=$busy)"
}

/**
 * The key-backup section's state.
 *
 * Arguments:
 *     prompt: The open passphrase prompt, or null when the section is idle.
 *     notice: The last finished outcome to report, or null.
 *     exportedDigest: With an [KeyBackupNotice.EXPORTED] notice, a digest of the key the saved file
 *         holds, so the caller can tell whether it is still the active key. Never the key itself.
 */
data class KeyBackupUiState(
    val prompt: KeyBackupPrompt? = null,
    val notice: KeyBackupNotice? = null,
    val exportedDigest: String? = null,
)

/** The file work only a live Android screen can do (CLAUDE.md: effects, not state). */
sealed interface KeyBackupEffect {
    /**
     * Write [content] through the Storage Access Framework.
     *
     * Arguments:
     *     fileName: The name to suggest in the create-document dialog.
     *     content: The sealed envelope. It carries no raw key material.
     */
    data class SaveFile(val fileName: String, val content: String) : KeyBackupEffect

    /** Ask the user for a backup file to restore from. */
    data object PickFile : KeyBackupEffect
}

/** What the user did, the one way a screen drives [KeyBackupController.handle]. */
sealed interface KeyBackupIntent {
    /** Begin a backup by asking for a passphrase. Nothing is read from the vault yet. */
    data object StartExport : KeyBackupIntent

    /** Begin a restore by asking for a file. The passphrase is asked for once there is one. */
    data object StartRestore : KeyBackupIntent

    /**
     * The picked file's contents arrived.
     *
     * Arguments:
     *     envelope: The file's text, or null when the screen could not read the file it was
     *         handed. Null is reported and stops there: there is nothing to try. Backing out of
     *         the picker is not a file at all, so the screen sends nothing for it.
     */
    data class FileChosen(val envelope: String?) : KeyBackupIntent {
        override fun toString(): String = "FileChosen(envelope=${envelope?.let { "<${it.length} chars>" }})"
    }

    /**
     * The passphrase field changed. Clears the last refusal.
     *
     * Arguments:
     *     value: The passphrase as typed.
     */
    data class PassphraseChanged(val value: String) : KeyBackupIntent {
        // Redacted like KeyBackupPrompt: an intent is as likely to reach a log as state is.
        override fun toString(): String = "PassphraseChanged(value=<redacted>)"
    }

    /**
     * The confirmation field changed (export only). Clears the last refusal.
     *
     * Arguments:
     *     value: The second copy as typed.
     */
    data class ConfirmationChanged(val value: String) : KeyBackupIntent {
        override fun toString(): String = "ConfirmationChanged(value=<redacted>)"
    }

    /** Run the prompted action. A second tap while one is running is ignored. */
    data object Submit : KeyBackupIntent

    /** Close the prompt, stopping any attempt it started. */
    data object Dismiss : KeyBackupIntent

    /**
     * The screen's write of a sealed envelope finished.
     *
     * Arguments:
     *     saved: True only when the bytes reached the chosen location.
     */
    data class SaveResult(val saved: Boolean) : KeyBackupIntent

    /**
     * The screen could not start a save or a pick because no app takes the request (a managed
     * profile can disable the document picker). Reported on its own, since blaming a file the
     * user never got to choose would send them looking for the wrong problem.
     */
    data object NoFilePicker : KeyBackupIntent
}

/**
 * Drives the key-backup flow (issue #371): back the store key up to a passphrase-sealed file, or
 * restore it from one. Settings and onboarding's restore step each own one privately and fold its
 * [state] into their own UiState and its [effects] into their own effects, so a screen still
 * reads one state and one effect stream (the MVI rule in CLAUDE.md).
 *
 * The phone is the sole durable custodian of the store key, so both directions of this flow are
 * consequential and the rules here are about not leaving the user worse off than before:
 *
 * - A refusal keeps the prompt open with the reason and the text already typed, rather than
 *   dropping the user back to the section with nothing to correct.
 * - Only the screen confirming the write counts as a backup. Sealing an envelope proves nothing
 *   about a file existing, and telling the user their key is safe when the write failed is the
 *   one lie this flow must not tell.
 * - A restore never runs on a file the screen could not read, and never on a payload that is not
 *   a 32-byte key, so the vault is not overwritten with something the Mac could never use.
 * - An attempt only writes back into the prompt it was started from. A derivation takes about a
 *   second, and the dialog can be dismissed inside that window, so a finishing attempt is dropped
 *   unless the prompt it belongs to is still the one on screen; otherwise a refused restore would
 *   land its message on a freshly opened export and clear that prompt's busy guard. The one
 *   result that still lands is an installed key, as a notice only: the user must hear that the
 *   phone's key changed even when they left the prompt that asked for it.
 *
 * The file I/O itself belongs to the screen: the Storage Access Framework needs an activity, and
 * keeping it out here is what makes the whole flow a JVM unit test.
 *
 * Arguments:
 *     backup: The seal and install seam.
 *     scope: Where an attempt runs; the owning ViewModel's scope in production.
 *     onRestored: Called once per key actually installed, including one that lands after the
 *         user left its prompt, since the vault changed either way. Onboarding uses it to move
 *         on to pairing.
 */
class KeyBackupController(
    private val backup: StoreKeyBackup,
    private val scope: CoroutineScope,
    private val onRestored: () -> Unit = {},
) {
    private val _state = MutableStateFlow(KeyBackupUiState())

    /** The flow's state, for the owning ViewModel to fold into its own. */
    val state: StateFlow<KeyBackupUiState> = _state.asStateFlow()

    private val _effects = Channel<KeyBackupEffect>(Channel.BUFFERED)

    /** The one-shot file actions, for the owning ViewModel to forward to its screen. */
    val effects: Flow<KeyBackupEffect> = _effects.receiveAsFlow()

    // Which prompt the screen is on. Bumped by everything that opens, replaces, or closes one, so
    // a finishing attempt can tell whether the prompt it started from is still there.
    private var generation = 0L

    // The running attempt, so backing out of the dialog stops the work rather than only hiding it.
    private var running: Job? = null

    /**
     * Apply one user action.
     *
     * Arguments:
     *     intent: What the user did.
     */
    fun handle(intent: KeyBackupIntent) {
        when (intent) {
            KeyBackupIntent.StartExport -> open(KeyBackupUiState(prompt = KeyBackupPrompt(KeyBackupMode.EXPORT)))

            KeyBackupIntent.StartRestore -> {
                open(KeyBackupUiState())
                _effects.trySend(KeyBackupEffect.PickFile)
            }

            is KeyBackupIntent.FileChosen ->
                open(
                    if (intent.envelope == null) {
                        KeyBackupUiState(notice = KeyBackupNotice.UNREADABLE_FILE)
                    } else {
                        KeyBackupUiState(prompt = KeyBackupPrompt(KeyBackupMode.RESTORE, envelope = intent.envelope))
                    },
                )

            is KeyBackupIntent.PassphraseChanged -> edit { it.copy(passphrase = intent.value, problem = null) }
            is KeyBackupIntent.ConfirmationChanged -> edit { it.copy(confirmation = intent.value, problem = null) }
            KeyBackupIntent.Submit -> submit()
            KeyBackupIntent.Dismiss -> dismiss()
            KeyBackupIntent.NoFilePicker -> open(KeyBackupUiState(notice = KeyBackupNotice.NO_FILE_PICKER))
            // Only the screen confirming the write counts as a backup (see the class rules).
            is KeyBackupIntent.SaveResult ->
                _state.value =
                    _state.value.copy(
                        notice = if (intent.saved) KeyBackupNotice.EXPORTED else KeyBackupNotice.SAVE_FAILED,
                        exportedDigest = if (intent.saved) sealedDigest else null,
                    )
        }
    }

    // The digest of the key the last sealed file holds, until the screen reports the write.
    private var sealedDigest: String? = null

    // Replace the whole section state with a new prompt (or none), as a new generation.
    private fun open(next: KeyBackupUiState) {
        generation++
        _state.value = next
    }

    // Edit the open prompt's fields in place; with no prompt open there is nothing to edit.
    private fun edit(change: (KeyBackupPrompt) -> KeyBackupPrompt) {
        val prompt = _state.value.prompt ?: return
        _state.value = _state.value.copy(prompt = change(prompt))
    }

    /**
     * Close the prompt, stopping any attempt it started.
     *
     * The cancel is what makes backing out mean something: the derivation is the slow part, its
     * result is discarded when the attempt is cancelled during it, and the vault write is the
     * last step, so a dismissal during the wait almost always stops before anything is installed.
     * An install that had already begun is left to finish (it is atomic, so the vault holds one
     * whole key either way) and is still reported, since the phone's key did change.
     */
    private fun dismiss() {
        generation++
        running?.cancel()
        running = null
        _state.value = _state.value.copy(prompt = null)
    }

    // A second tap while an attempt is running is ignored.
    private fun submit() {
        val prompt = _state.value.prompt ?: return
        if (prompt.busy) return
        val mine = ++generation
        _state.value = _state.value.copy(prompt = prompt.copy(busy = true, problem = null))
        running =
            scope.launch {
                val outcome = attempt(prompt)
                if (outcome == Outcome.Installed) onRestored()
                when {
                    mine == generation -> finish(outcome)
                    // The user has moved on, but the vault changed under them, so the notice is
                    // set anyway. Whatever prompt they opened since is left as it is.
                    outcome == Outcome.Installed ->
                        _state.value = _state.value.copy(notice = KeyBackupNotice.RESTORED)
                    // Any other result belongs to a prompt that is no longer there.
                    else -> Unit
                }
            }
    }

    /**
     * Run the prompted action and report what came back.
     *
     * Deliberately pure: it touches no state, so nothing has to be undone when the outcome turns
     * out to belong to a prompt the user has already left. A restore prompt always carries the
     * file it was opened with; an empty one would come back "not a backup" from the codec, which
     * is the honest answer either way.
     */
    private suspend fun attempt(prompt: KeyBackupPrompt): Outcome =
        when (prompt.mode) {
            KeyBackupMode.EXPORT ->
                when (val result = backup.export(prompt.passphrase, prompt.confirmation)) {
                    is ExportResult.Ready -> Outcome.Sealed(result.envelope, result.keyDigest)
                    is ExportResult.Failed -> Outcome.Refused(KeyBackupProblem.Export(result.reason))
                }

            KeyBackupMode.RESTORE ->
                when (val result = backup.restore(prompt.envelope.orEmpty(), prompt.passphrase)) {
                    RestoreResult.Restored -> Outcome.Installed
                    is RestoreResult.Failed -> Outcome.Refused(KeyBackupProblem.Restore(result.reason))
                }
        }

    private suspend fun finish(outcome: Outcome) {
        when (outcome) {
            is Outcome.Sealed -> {
                // The prompt closes here, but no notice is set: the key is not backed up until
                // the screen reports the file was written.
                _state.value = _state.value.copy(prompt = null)
                sealedDigest = outcome.keyDigest
                _effects.send(KeyBackupEffect.SaveFile(FILE_NAME, outcome.envelope))
            }

            Outcome.Installed -> _state.value = KeyBackupUiState(notice = KeyBackupNotice.RESTORED)

            // The refusal keeps the prompt open, holding what was typed, so it can be corrected
            // in place rather than started over.
            is Outcome.Refused -> {
                val prompt = _state.value.prompt
                if (prompt != null) {
                    _state.value = _state.value.copy(prompt = prompt.copy(problem = outcome.problem, busy = false))
                }
            }
        }
    }

    /** What one attempt produced, before it is applied to the screen. */
    private sealed interface Outcome {
        /**
         * The key is sealed and the file is ready to write.
         *
         * Arguments:
         *     envelope: The sealed envelope.
         */
        data class Sealed(val envelope: String, val keyDigest: String) : Outcome

        /** The file's key is now this phone's key. */
        data object Installed : Outcome

        /**
         * Nothing happened.
         *
         * Arguments:
         *     problem: Why, for the prompt to show.
         */
        data class Refused(val problem: KeyBackupProblem) : Outcome
    }

    companion object {
        /** The name suggested in the create-document dialog. */
        const val FILE_NAME = "sotto-store-key.backup"
    }
}
