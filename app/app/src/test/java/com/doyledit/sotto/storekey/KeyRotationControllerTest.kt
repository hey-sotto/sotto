// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class KeyRotationControllerTest {
    private class ScriptedRotation(
        val rotateAnswers: MutableList<RotateResult> = mutableListOf(),
        val confirmAnswers: MutableList<ConfirmResult> = mutableListOf(),
        private val events: MutableList<String>,
    ) : StoreRotationClient {
        val rotateCalls = mutableListOf<Pair<String, String>>()
        val confirmCalls = mutableListOf<String>()
        var gate: CompletableDeferred<Unit>? = null

        override suspend fun rotate(
            oldKeyB64: String,
            newKeyB64: String,
        ): RotateResult {
            events += "rotate"
            rotateCalls += oldKeyB64 to newKeyB64
            gate?.await()
            return rotateAnswers.removeFirstOrNull() ?: RotateResult.Rotated
        }

        override suspend fun confirm(keyB64: String): ConfirmResult {
            events += "confirm"
            confirmCalls += keyB64
            return confirmAnswers.removeFirstOrNull() ?: ConfirmResult.Confirmed
        }
    }

    @Suppress("LongParameterList")
    private class Rig(
        pending: ByteArray? = null,
        readiness: Readiness = Readiness.Ready,
        paired: Boolean = true,
        unlockAnswers: List<UnlockResult> = emptyList(),
        rotate: List<RotateResult> = emptyList(),
        confirm: List<ConfirmResult> = emptyList(),
        val state: FakeRotationState = FakeRotationState(),
    ) {
        val events = mutableListOf<String>()
        val vault = RotatingFakeVault(pending = pending, events = events)
        val rotation = ScriptedRotation(rotate.toMutableList(), confirm.toMutableList(), events)
        val unlock = ScriptedUnlockClient(readiness, unlockAnswers.toMutableList())
        val deliverer = StoreKeyDeliverer(vault, unlock)
        val oldKey = vault.active!!.copyOf()
        val controller =
            KeyRotationController(
                vault = vault,
                client = rotation,
                readiness = { unlock.readiness() },
                deliverer = deliverer,
                state = state,
                paired = { paired },
            )
    }

    @Test
    fun successPromotesThenConfirmsAndOwesTheBackup() =
        runTest {
            val rig = Rig()

            rig.controller.rotate()

            val status = rig.controller.status.value
            assertEquals(RotationOutcome.Rotated, status.outcome)
            assertTrue("the owner must back the new key up", status.backupOwed && rig.state.backupOwed)
            assertEquals(listOf("begin", "rotate", "promote", "confirm"), rig.events)
            val (old, new) = rig.rotation.rotateCalls.single()
            assertEquals(b64(rig.oldKey), old)
            assertEquals(b64(rig.vault.active!!), new)
            assertEquals("confirm carries the new key", new, rig.rotation.confirmCalls.single())
            assertFalse("confirmed, so nothing owed", rig.state.confirmOwed)
            assertNull(rig.vault.pending)
        }

    @Test
    fun theConfirmIsOwedBeforeTheFirstConfirmAttempt() =
        runTest {
            val rig = Rig(confirm = List(4) { ConfirmResult.Failed })

            rig.controller.rotate()

            assertTrue("every retry failed, so it is still owed (persisted)", rig.state.confirmOwed)
            assertEquals(4, rig.rotation.confirmCalls.size)
        }

    @Test
    fun confirmRetriesOnTransportFailureAndInProgressWithBackoff() =
        runTest {
            val rig =
                Rig(confirm = listOf(ConfirmResult.Failed, ConfirmResult.RotationInProgress, ConfirmResult.Confirmed))

            rig.controller.rotate()

            assertEquals(3, rig.rotation.confirmCalls.size)
            assertFalse(rig.state.confirmOwed)
            assertTrue("backoff used virtual time", testScheduler.currentTime > 0)
        }

    @Test
    fun anOwedConfirmIsRetriedOnTheNextStart() =
        runTest {
            val state = FakeRotationState(confirmOwed = true, backupOwed = true)
            val rig = Rig(state = state)

            rig.controller.resumeOwedConfirm()

            assertEquals(listOf("confirm"), rig.events)
            assertEquals(b64(rig.vault.active!!), rig.rotation.confirmCalls.single())
            assertFalse(state.confirmOwed)
        }

    @Test
    fun nothingOwedMeansNoConfirmOnStart() =
        runTest {
            val rig = Rig()
            rig.controller.resumeOwedConfirm()
            assertTrue(rig.rotation.confirmCalls.isEmpty())
        }

    @Test
    fun aLockedOrMismatchedOrCopyFailedConfirmStopsRetrying() =
        runTest {
            for (answer in listOf(ConfirmResult.Locked, ConfirmResult.KeyMismatch, ConfirmResult.CopyNotDeleted)) {
                val rig = Rig(confirm = listOf(answer))
                rig.controller.rotate()
                assertEquals("$answer", 1, rig.rotation.confirmCalls.size)
                assertFalse("$answer is final", rig.state.confirmOwed)
                assertEquals(answer == ConfirmResult.CopyNotDeleted, rig.controller.status.value.copyNotDeleted)
            }
        }

    @Test
    fun everyDefiniteFailureKeepsTheOldKeyAndDiscardsPending() =
        runTest {
            val cases =
                mapOf(
                    RotateResult.InvalidKey to RotationOutcome.RolledBack(null),
                    RotateResult.Failed("col x") to RotationOutcome.RolledBack("col x"),
                    RotateResult.EncryptionDisabled to RotationOutcome.EncryptionDisabled,
                    RotateResult.KeyMismatch to RotationOutcome.OldKeyRefused,
                    RotateResult.RotationInProgress to RotationOutcome.TryAgain,
                    RotateResult.BusyRetry to RotationOutcome.TryAgain,
                    RotateResult.Locked to RotationOutcome.MacLocked,
                    RotateResult.NotSent to RotationOutcome.MacUnreachable,
                )
            for ((answer, expected) in cases) {
                val rig = Rig(rotate = listOf(answer))

                rig.controller.rotate()

                assertEquals("$answer", expected, rig.controller.status.value.outcome)
                assertArrayEquals("$answer keeps the old key", rig.oldKey, rig.vault.active)
                assertNull("$answer discards pending", rig.vault.pending)
                assertTrue(rig.rotation.confirmCalls.isEmpty())
                assertFalse(rig.state.confirmOwed || rig.state.backupOwed)
            }
        }

    @Test
    fun aLostResponseKeepsPendingAndLeavesTheRotationUnresolved() =
        runTest {
            val rig = Rig(rotate = listOf(RotateResult.Unknown))

            rig.controller.rotate()

            assertEquals(RotationOutcome.Unresolved, rig.controller.status.value.outcome)
            assertTrue(rig.controller.status.value.unresolved)
            assertArrayEquals(rig.oldKey, rig.vault.active)
            assertEquals("pending kept", 32, rig.vault.pending!!.size)
            assertTrue(rig.rotation.confirmCalls.isEmpty())
        }

    @Test
    fun refusesWhenUnpairedNotReadyOrTheMismatchHoldIsSet() =
        runTest {
            val unpaired = Rig(paired = false)
            unpaired.controller.rotate()
            assertEquals(RotationOutcome.NotPaired, unpaired.controller.status.value.outcome)

            val locked = Rig(readiness = Readiness.Locked)
            locked.controller.rotate()
            assertEquals(RotationOutcome.MacLocked, locked.controller.status.value.outcome)

            val away = Rig(readiness = Readiness.Unavailable)
            away.controller.rotate()
            assertEquals(RotationOutcome.MacUnreachable, away.controller.status.value.outcome)

            val mismatched = Rig(readiness = Readiness.Locked, unlockAnswers = listOf(UnlockResult.KeyMismatch))
            mismatched.deliverer.ensureUnlocked()
            assertTrue(mismatched.deliverer.keyMismatch.value)
            mismatched.controller.rotate()
            assertEquals(RotationOutcome.MismatchHeld, mismatched.controller.status.value.outcome)

            for (rig in listOf(unpaired, locked, away, mismatched)) {
                assertTrue("no request sent", rig.rotation.rotateCalls.isEmpty())
                assertNull("no key minted", rig.vault.pending)
            }
        }

    @Test
    fun aSecondRotateWhileOneIsRunningIsIgnored() =
        runTest {
            val rig = Rig()
            rig.rotation.gate = CompletableDeferred()

            val first = async { rig.controller.rotate() }
            advanceUntilIdle()
            assertTrue(rig.controller.status.value.inFlight)
            rig.controller.rotate()
            assertEquals(1, rig.rotation.rotateCalls.size)

            rig.rotation.gate!!.complete(Unit)
            first.await()
            assertFalse(rig.controller.status.value.inFlight)
        }

    @Test
    fun anOldPendingKeyTheMacHoldsIsPromotedInsteadOfRotatingAgain() =
        runTest {
            val rig = Rig(pending = ByteArray(32) { 55 }, confirm = listOf(ConfirmResult.Confirmed))

            rig.controller.rotate()

            assertEquals(RotationOutcome.Rotated, rig.controller.status.value.outcome)
            assertTrue(rig.state.backupOwed)
            assertTrue("no new rotation", rig.rotation.rotateCalls.isEmpty())
            assertArrayEquals(ByteArray(32) { 55 }, rig.vault.active)
            assertNull(rig.vault.pending)
        }

    @Test
    fun anOldPendingKeyTheMacDoesNotHoldIsDiscardedThenRotationProceeds() =
        runTest {
            val rig =
                Rig(
                    pending = ByteArray(32) { 55 },
                    confirm = listOf(ConfirmResult.KeyMismatch, ConfirmResult.Confirmed),
                )

            rig.controller.rotate()

            assertEquals(RotationOutcome.Rotated, rig.controller.status.value.outcome)
            assertEquals(1, rig.rotation.rotateCalls.size)
            assertEquals(b64(rig.oldKey), rig.rotation.rotateCalls.single().first)
        }

    @Test
    fun anOldPendingKeyThatCannotBeResolvedBlocksANewRotation() =
        runTest {
            val rig = Rig(pending = ByteArray(32) { 55 }, confirm = listOf(ConfirmResult.Failed))

            rig.controller.rotate()

            assertEquals(RotationOutcome.Unresolved, rig.controller.status.value.outcome)
            assertTrue(rig.rotation.rotateCalls.isEmpty())
            assertEquals("kept", 32, rig.vault.pending!!.size)
        }

    @Test
    fun backupDoneClearsTheOwedBackup() =
        runTest {
            val rig = Rig()
            rig.controller.rotate()
            rig.controller.backupDone()
            assertFalse(rig.state.backupOwed)
            assertFalse(rig.controller.status.value.backupOwed)
        }

    @Test
    fun resetClearsEveryFlagAndTheOutcome() =
        runTest {
            val rig = Rig(rotate = listOf(RotateResult.Unknown))
            rig.state.confirmOwed = true
            rig.state.backupOwed = true
            rig.controller.rotate()

            rig.controller.reset()

            assertEquals(RotationStatus(), rig.controller.status.value)
            assertFalse(rig.state.confirmOwed || rig.state.backupOwed)
        }

    @Test
    fun refreshReadsOwedFlagsAndAPendingKeyFromTheStores() =
        runTest {
            val rig = Rig(pending = ByteArray(32) { 5 }, state = FakeRotationState(backupOwed = true))
            rig.controller.refresh()
            assertTrue(rig.controller.status.value.unresolved)
            assertTrue(rig.controller.status.value.backupOwed)
        }
}
