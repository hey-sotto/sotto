// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

import app.cash.turbine.test
import com.doyledit.sotto.storekey.ExportFailure
import com.doyledit.sotto.storekey.ExportResult
import com.doyledit.sotto.storekey.RestoreFailure
import com.doyledit.sotto.storekey.RestoreResult
import com.doyledit.sotto.storekey.StoreKeyBackup
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The settings key-backup flow (issue #371).
 *
 * The rules under test are the ones that keep a user from ending up with a file they cannot
 * open or a key they cannot recover: the passphrase prompt stays open with a stated reason
 * whenever the attempt was refused, a restore never runs on a file the screen could not read,
 * and an export only counts as a backup once the screen confirms the file was written.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class KeyBackupControllerTest {
    private val passphrase = "correct horse battery staple"

    private class FakeBackup(
        private val exportResult: ExportResult = ExportResult.Ready(ENVELOPE, "digest"),
        private val restoreResult: RestoreResult = RestoreResult.Restored,
    ) : StoreKeyBackup {
        val exports = mutableListOf<Pair<String, String>>()
        val restores = mutableListOf<Pair<String, String>>()

        override suspend fun export(
            passphrase: String,
            confirmation: String,
        ): ExportResult {
            exports += passphrase to confirmation
            return exportResult
        }

        override suspend fun restore(
            envelope: String,
            passphrase: String,
        ): RestoreResult {
            restores += envelope to passphrase
            return restoreResult
        }

        companion object {
            const val ENVELOPE = "sotto:storekey-backup:v1:c2FsdA==:600000:c2VhbGVk"
        }
    }

    @Test
    fun startingAnExportOpensAnEmptyPassphrasePrompt() =
        runTest {
            val controller = KeyBackupController(FakeBackup(), this)

            controller.handle(KeyBackupIntent.StartExport)

            val prompt = controller.state.value.prompt
            assertEquals(KeyBackupMode.EXPORT, prompt?.mode)
            assertEquals("", prompt?.passphrase)
            assertNull(controller.state.value.notice)
        }

    @Test
    fun submittingAnExportHandsTheSealedEnvelopeToTheScreenToWrite() =
        runTest {
            val backup = FakeBackup()
            val controller = KeyBackupController(backup, this)

            controller.effects.test {
                controller.handle(KeyBackupIntent.StartExport)
                controller.handle(KeyBackupIntent.PassphraseChanged(passphrase))
                controller.handle(KeyBackupIntent.ConfirmationChanged(passphrase))
                controller.handle(KeyBackupIntent.Submit)
                advanceUntilIdle()

                assertEquals(
                    KeyBackupEffect.SaveFile(KeyBackupController.FILE_NAME, FakeBackup.ENVELOPE),
                    awaitItem(),
                )
            }
            assertEquals(listOf(passphrase to passphrase), backup.exports)
            assertNull("the prompt closes once the file is on its way out", controller.state.value.prompt)
        }

    @Test
    fun aRefusedExportKeepsThePromptOpenWithTheReason() =
        runTest {
            val backup = FakeBackup(exportResult = ExportResult.Failed(ExportFailure.PASSPHRASE_TOO_SHORT))
            val controller = KeyBackupController(backup, this)

            controller.effects.test {
                controller.handle(KeyBackupIntent.StartExport)
                controller.handle(KeyBackupIntent.PassphraseChanged("short"))
                controller.handle(KeyBackupIntent.Submit)
                advanceUntilIdle()

                expectNoEvents()
            }
            val prompt = controller.state.value.prompt
            assertEquals(KeyBackupProblem.Export(ExportFailure.PASSPHRASE_TOO_SHORT), prompt?.problem)
            assertEquals("the typed passphrase is kept so it can be corrected", "short", prompt?.passphrase)
            assertTrue("and it is no longer working", prompt?.busy == false)
        }

    @Test
    fun onlyTheScreenConfirmingTheWriteCountsAsABackup() =
        runTest {
            val controller = KeyBackupController(FakeBackup(), this)

            controller.handle(KeyBackupIntent.StartExport)
            controller.handle(KeyBackupIntent.PassphraseChanged(passphrase))
            controller.handle(KeyBackupIntent.ConfirmationChanged(passphrase))
            controller.handle(KeyBackupIntent.Submit)
            advanceUntilIdle()
            assertNull("sealing alone is not a saved file", controller.state.value.notice)

            controller.handle(KeyBackupIntent.SaveResult(saved = true))

            assertEquals(KeyBackupNotice.EXPORTED, controller.state.value.notice)
        }

    @Test
    fun aWriteThatFailedIsReportedRatherThanLookingLikeABackup() =
        runTest {
            val controller = KeyBackupController(FakeBackup(), this)

            controller.handle(KeyBackupIntent.SaveResult(saved = false))

            assertEquals(KeyBackupNotice.SAVE_FAILED, controller.state.value.notice)
        }

    @Test
    fun restoringAsksTheScreenForAFileBeforeItAsksForAPassphrase() =
        runTest {
            val controller = KeyBackupController(FakeBackup(), this)

            controller.effects.test {
                controller.handle(KeyBackupIntent.StartRestore)
                advanceUntilIdle()

                assertEquals(KeyBackupEffect.PickFile, awaitItem())
            }
            assertNull("no passphrase is asked for until there is a file", controller.state.value.prompt)
        }

    @Test
    fun aFileTheScreenCouldNotReadIsReportedWithoutOpeningThePrompt() =
        runTest {
            val backup = FakeBackup()
            val controller = KeyBackupController(backup, this)

            controller.handle(KeyBackupIntent.StartRestore)
            controller.handle(KeyBackupIntent.FileChosen(null))
            advanceUntilIdle()

            assertEquals(KeyBackupNotice.UNREADABLE_FILE, controller.state.value.notice)
            assertNull(controller.state.value.prompt)
            assertTrue(backup.restores.isEmpty())
        }

    @Test
    fun aPhoneWithNoFilePickerSaysSoRatherThanBlamingAFile() =
        runTest {
            val backup = FakeBackup()
            val controller = KeyBackupController(backup, this)

            controller.handle(KeyBackupIntent.StartRestore)
            controller.handle(KeyBackupIntent.NoFilePicker)
            advanceUntilIdle()

            assertEquals(KeyBackupNotice.NO_FILE_PICKER, controller.state.value.notice)
            assertNull(controller.state.value.prompt)
            assertTrue(backup.restores.isEmpty())
        }

    @Test
    fun aChosenFileOpensThePromptAndSubmittingInstallsTheKey() =
        runTest {
            val backup = FakeBackup()
            val controller = KeyBackupController(backup, this)

            controller.handle(KeyBackupIntent.StartRestore)
            controller.handle(KeyBackupIntent.FileChosen(FakeBackup.ENVELOPE))
            assertEquals(KeyBackupMode.RESTORE, controller.state.value.prompt?.mode)

            controller.handle(KeyBackupIntent.PassphraseChanged(passphrase))
            controller.handle(KeyBackupIntent.Submit)
            advanceUntilIdle()

            assertEquals(listOf(FakeBackup.ENVELOPE to passphrase), backup.restores)
            assertNull(controller.state.value.prompt)
            assertEquals(KeyBackupNotice.RESTORED, controller.state.value.notice)
        }

    @Test
    fun anInstalledKeyIsReportedToTheOwner() =
        runTest {
            var restored = 0
            val controller = KeyBackupController(FakeBackup(), this, onRestored = { restored++ })

            controller.handle(KeyBackupIntent.StartRestore)
            controller.handle(KeyBackupIntent.FileChosen(FakeBackup.ENVELOPE))
            controller.handle(KeyBackupIntent.PassphraseChanged(passphrase))
            controller.handle(KeyBackupIntent.Submit)
            advanceUntilIdle()

            assertEquals(1, restored)
        }

    @Test
    fun aRefusedRestoreIsNotReportedAsInstalled() =
        runTest {
            var restored = 0
            val backup = FakeBackup(restoreResult = RestoreResult.Failed(RestoreFailure.WRONG_PASSPHRASE))
            val controller = KeyBackupController(backup, this, onRestored = { restored++ })

            controller.handle(KeyBackupIntent.StartRestore)
            controller.handle(KeyBackupIntent.FileChosen(FakeBackup.ENVELOPE))
            controller.handle(KeyBackupIntent.PassphraseChanged("not the passphrase at all"))
            controller.handle(KeyBackupIntent.Submit)
            advanceUntilIdle()

            assertEquals(0, restored)
        }

    @Test
    fun aKeyInstalledAfterTheUserMovedOnIsStillReported() =
        runTest {
            // The prompt is gone, but the vault really did change, so whoever is watching for a
            // restore (onboarding) has to hear about it rather than go on believing nothing moved.
            var restored = 0
            val controller = KeyBackupController(FakeBackup(), this, onRestored = { restored++ })

            controller.handle(KeyBackupIntent.StartRestore)
            controller.handle(KeyBackupIntent.FileChosen(FakeBackup.ENVELOPE))
            controller.handle(KeyBackupIntent.PassphraseChanged(passphrase))
            controller.handle(KeyBackupIntent.Submit)
            controller.handle(KeyBackupIntent.StartExport)
            advanceUntilIdle()

            assertEquals(1, restored)
            assertEquals(KeyBackupMode.EXPORT, controller.state.value.prompt?.mode)
        }

    @Test
    fun aWrongPassphraseOnRestoreKeepsThePromptOpenWithTheReason() =
        runTest {
            val backup = FakeBackup(restoreResult = RestoreResult.Failed(RestoreFailure.WRONG_PASSPHRASE))
            val controller = KeyBackupController(backup, this)

            controller.handle(KeyBackupIntent.StartRestore)
            controller.handle(KeyBackupIntent.FileChosen(FakeBackup.ENVELOPE))
            controller.handle(KeyBackupIntent.PassphraseChanged("not the passphrase at all"))
            controller.handle(KeyBackupIntent.Submit)
            advanceUntilIdle()

            val prompt = controller.state.value.prompt
            assertEquals(KeyBackupProblem.Restore(RestoreFailure.WRONG_PASSPHRASE), prompt?.problem)
            assertEquals(
                "the file is kept so a second try needs no second pick",
                FakeBackup.ENVELOPE,
                prompt?.envelope,
            )
            assertNull(controller.state.value.notice)
        }

    @Test
    fun typingAgainClearsTheLastProblem() =
        runTest {
            val backup = FakeBackup(exportResult = ExportResult.Failed(ExportFailure.PASSPHRASE_MISMATCH))
            val controller = KeyBackupController(backup, this)

            controller.handle(KeyBackupIntent.StartExport)
            controller.handle(KeyBackupIntent.PassphraseChanged(passphrase))
            controller.handle(KeyBackupIntent.Submit)
            advanceUntilIdle()
            controller.handle(KeyBackupIntent.ConfirmationChanged(passphrase))

            assertNull(controller.state.value.prompt?.problem)
        }

    @Test
    fun anAttemptRefusedAfterTheUserMovedOnDoesNotWriteIntoTheNextPrompt() =
        runTest {
            // Dismissing does not un-ring the bell: the attempt may already be past the point of
            // cancelling. What it must never do is land its refusal on whatever the user opened
            // next, which would both mislabel that prompt and clear its busy guard.
            val backup = FakeBackup(restoreResult = RestoreResult.Failed(RestoreFailure.WRONG_PASSPHRASE))
            val controller = KeyBackupController(backup, this)

            controller.handle(KeyBackupIntent.StartRestore)
            controller.handle(KeyBackupIntent.FileChosen(FakeBackup.ENVELOPE))
            controller.handle(KeyBackupIntent.PassphraseChanged("not the passphrase at all"))
            controller.handle(KeyBackupIntent.Submit)
            controller.handle(KeyBackupIntent.Dismiss)
            controller.handle(KeyBackupIntent.StartExport)
            advanceUntilIdle()

            val prompt = controller.state.value.prompt
            assertEquals(KeyBackupMode.EXPORT, prompt?.mode)
            assertNull("the abandoned restore's refusal stayed with the abandoned restore", prompt?.problem)
        }

    @Test
    fun aRefusalThatOutlivesItsPromptDoesNotLandOnTheNextOne() =
        runTest {
            // Unlike the dismiss case above, nothing cancels this attempt, so it is the
            // generation check alone that keeps its refusal off the prompt opened after it.
            val backup = FakeBackup(restoreResult = RestoreResult.Failed(RestoreFailure.WRONG_PASSPHRASE))
            val controller = KeyBackupController(backup, this)

            controller.handle(KeyBackupIntent.StartRestore)
            controller.handle(KeyBackupIntent.FileChosen(FakeBackup.ENVELOPE))
            controller.handle(KeyBackupIntent.PassphraseChanged("not the passphrase at all"))
            controller.handle(KeyBackupIntent.Submit)
            controller.handle(KeyBackupIntent.StartExport)
            advanceUntilIdle()

            assertEquals("the attempt did run", 1, backup.restores.size)
            val prompt = controller.state.value.prompt
            assertEquals(KeyBackupMode.EXPORT, prompt?.mode)
            assertNull(prompt?.problem)
            assertTrue("the new prompt's busy guard is untouched", prompt?.busy == false)
        }

    @Test
    fun aKeyInstalledAfterTheUserMovedOnStillSaysSo() =
        runTest {
            val controller = KeyBackupController(FakeBackup(), this)

            controller.handle(KeyBackupIntent.StartRestore)
            controller.handle(KeyBackupIntent.FileChosen(FakeBackup.ENVELOPE))
            controller.handle(KeyBackupIntent.PassphraseChanged(passphrase))
            controller.handle(KeyBackupIntent.Submit)
            controller.handle(KeyBackupIntent.StartExport)
            advanceUntilIdle()

            assertEquals(KeyBackupNotice.RESTORED, controller.state.value.notice)
            val prompt = controller.state.value.prompt
            assertEquals("the prompt opened since is left alone", KeyBackupMode.EXPORT, prompt?.mode)
        }

    @Test
    fun thePromptNeverPrintsThePassphrase() {
        val prompt = KeyBackupPrompt(KeyBackupMode.EXPORT, passphrase = passphrase, confirmation = passphrase)

        assertTrue(prompt.toString(), passphrase !in prompt.toString())
    }

    @Test
    fun theTypingIntentsNeverPrintThePassphrase() {
        // Intents pass through the ViewModel and anything that logs them, exactly as state does.
        val typed =
            listOf(
                KeyBackupIntent.PassphraseChanged(passphrase),
                KeyBackupIntent.ConfirmationChanged(passphrase),
            )

        typed.forEach { assertTrue(it.toString(), passphrase !in it.toString()) }
    }

    @Test
    fun anAttemptThatSucceedsAfterTheUserMovedOnDoesNotCloseTheNextPrompt() =
        runTest {
            val controller = KeyBackupController(FakeBackup(), this)

            controller.handle(KeyBackupIntent.StartExport)
            controller.handle(KeyBackupIntent.PassphraseChanged(passphrase))
            controller.handle(KeyBackupIntent.ConfirmationChanged(passphrase))
            controller.handle(KeyBackupIntent.Submit)
            controller.handle(KeyBackupIntent.Dismiss)
            controller.handle(KeyBackupIntent.StartRestore)
            controller.handle(KeyBackupIntent.FileChosen(FakeBackup.ENVELOPE))
            advanceUntilIdle()

            assertEquals(KeyBackupMode.RESTORE, controller.state.value.prompt?.mode)
        }

    @Test
    fun dismissingThePromptRunsNothing() =
        runTest {
            val backup = FakeBackup()
            val controller = KeyBackupController(backup, this)

            controller.handle(KeyBackupIntent.StartExport)
            controller.handle(KeyBackupIntent.PassphraseChanged(passphrase))
            controller.handle(KeyBackupIntent.Dismiss)
            advanceUntilIdle()

            assertNull(controller.state.value.prompt)
            assertTrue(backup.exports.isEmpty())
        }
}
