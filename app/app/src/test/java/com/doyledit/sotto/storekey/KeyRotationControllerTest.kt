// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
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
        val probeAnswers: MutableList<ProbeResult> = mutableListOf(),
        private val events: MutableList<String>,
    ) : StoreRotationClient {
        val rotateCalls = mutableListOf<Pair<String, String>>()
        val confirmCalls = mutableListOf<String>()
        val probeCalls = mutableListOf<String>()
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

        override suspend fun probe(keyB64: String): ProbeResult {
            events += "probe"
            probeCalls += keyB64
            return probeAnswers.removeFirstOrNull() ?: ProbeResult.Verified
        }
    }

    @Suppress("LongParameterList")
    private class Rig(
        scope: CoroutineScope,
        pending: ByteArray? = null,
        readiness: Readiness = Readiness.Ready,
        paired: Boolean = true,
        unlockAnswers: List<UnlockResult> = emptyList(),
        rotate: List<RotateResult> = emptyList(),
        confirm: List<ConfirmResult> = emptyList(),
        probe: List<ProbeResult> = emptyList(),
        state: FakeRotationState? = null,
        peer: String? = null,
        readinessGate: CompletableDeferred<Unit>? = null,
        readinessTimeoutMs: Long = KeyRotationController.DEFAULT_READINESS_TIMEOUT_MS,
        confirmBackoffMs: List<Long> = KeyRotationController.DEFAULT_BACKOFF_MS,
    ) {
        val events = mutableListOf<String>()
        val state: FakeRotationState = state ?: FakeRotationState(events = events)
        val vault = RotatingFakeVault(pending = pending, events = events)
        val rotation = ScriptedRotation(rotate.toMutableList(), confirm.toMutableList(), probe.toMutableList(), events)
        val unlock = ScriptedUnlockClient(readiness, unlockAnswers.toMutableList())
        val deliverer = StoreKeyDeliverer(vault, unlock)
        val oldKey = vault.active!!.copyOf()
        val controller =
            KeyRotationController(
                vault = vault,
                client = rotation,
                readiness = {
                    readinessGate?.await()
                    unlock.readiness()
                },
                deliverer = deliverer,
                state = this.state,
                paired = { paired },
                peerId = { peer },
                scope = scope,
                confirmBackoffMs = confirmBackoffMs,
                readinessTimeoutMs = readinessTimeoutMs,
            )
    }

    // The owner saved a backup of the key that is active now; the confirm it releases runs in scope.
    private suspend fun TestScope.backUp(rig: Rig) {
        rig.controller.backupDone(storeKeyDigest(rig.vault.active!!))
        advanceUntilIdle()
    }

    @Test
    fun aVaultFaultReadingThePendingSlotFailsSafeAsUnresolvedAndUnreadable() =
        runTest {
            val rig = Rig(this)
            rig.vault.peekPendingFault = java.io.IOException("keystore not ready")

            rig.controller.refresh()

            val status = rig.controller.status.value
            assertTrue("export stays off", status.unresolved)
            assertTrue(status.keyStoreUnreadable)

            rig.vault.peekPendingFault = null
            rig.controller.refresh()
            assertFalse(rig.controller.status.value.unresolved)
            assertFalse(rig.controller.status.value.keyStoreUnreadable)
        }

    @Test
    fun aVaultFaultNeverSendsAProbeOrARotation() =
        runTest {
            val rig = Rig(this)
            rig.vault.peekPendingFault = java.io.IOException("keystore not ready")

            rig.controller.settlePending()

            assertTrue(rig.rotation.probeCalls.isEmpty() && rig.rotation.rotateCalls.isEmpty())
            assertTrue(rig.controller.status.value.unresolved)
        }

    @Test
    fun successPromotesAndHoldsTheConfirmUntilTheBackupIsSaved() =
        runTest {
            val rig = Rig(this)

            rig.controller.rotate()

            val status = rig.controller.status.value
            assertEquals(RotationOutcome.Rotated, status.outcome)
            assertTrue("the owner must back the new key up", status.backupOwed && rig.state.backupOwed)
            assertEquals(
                "no confirm before the backup (the copy is the old backup's only data)",
                listOf("begin", "rotate", "owe", "promote"),
                rig.events,
            )
            assertTrue(rig.state.confirmOwed)
            val (old, new) = rig.rotation.rotateCalls.single()
            assertEquals(b64(rig.oldKey), old)
            assertEquals(b64(rig.vault.active!!), new)
            assertNull(rig.vault.pending)

            backUp(rig)

            assertEquals("confirm carries the new key", new, rig.rotation.confirmCalls.single())
            assertFalse("confirmed, so nothing owed", rig.state.confirmOwed || rig.state.backupOwed)
        }

    @Test
    fun theConfirmIsOwedBeforeTheFirstConfirmAttempt() =
        runTest {
            val rig = Rig(this, confirm = List(4) { ConfirmResult.Failed })

            rig.controller.rotate()
            backUp(rig)

            assertTrue("every retry failed, so it is still owed (persisted)", rig.state.confirmOwed)
            assertEquals(4, rig.rotation.confirmCalls.size)
        }

    @Test
    fun confirmRetriesOnTransportFailureAndInProgressWithBackoff() =
        runTest {
            val rig =
                Rig(
                    this,
                    confirm = listOf(ConfirmResult.Failed, ConfirmResult.RotationInProgress, ConfirmResult.Confirmed),
                )

            rig.controller.rotate()
            backUp(rig)

            assertEquals(3, rig.rotation.confirmCalls.size)
            assertFalse(rig.state.confirmOwed)
            assertTrue("backoff used virtual time", testScheduler.currentTime > 0)
        }

    @Test
    fun anOwedConfirmIsRetriedOnTheNextStart() =
        runTest {
            val state = FakeRotationState(confirmOwed = true, backupOwed = false)
            val rig = Rig(this, state = state)

            rig.controller.resumeOwedConfirm()

            assertEquals(listOf("confirm"), rig.events)
            assertEquals(b64(rig.vault.active!!), rig.rotation.confirmCalls.single())
            assertFalse(state.confirmOwed)
        }

    @Test
    fun nothingOwedMeansNoConfirmOnStart() =
        runTest {
            val rig = Rig(this)
            rig.controller.resumeOwedConfirm()
            assertTrue(rig.rotation.confirmCalls.isEmpty())
        }

    @Test
    fun aLockedOrMismatchedOrCopyFailedConfirmStopsRetrying() =
        runTest {
            val finals =
                listOf(
                    ConfirmResult.Locked,
                    ConfirmResult.KeyMismatch,
                    ConfirmResult.CopyNotDeleted,
                    ConfirmResult.InvalidKey,
                    ConfirmResult.Rejected,
                )
            for (answer in finals) {
                val rig = Rig(this, confirm = listOf(answer))
                rig.controller.rotate()
                backUp(rig)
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
                val rig = Rig(this, rotate = listOf(answer))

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
            val rig = Rig(this, rotate = listOf(RotateResult.Unknown))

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
            val unpaired = Rig(this, paired = false)
            unpaired.controller.rotate()
            assertEquals(RotationOutcome.NotPaired, unpaired.controller.status.value.outcome)

            val locked = Rig(this, readiness = Readiness.Locked)
            locked.controller.rotate()
            assertEquals(RotationOutcome.MacLocked, locked.controller.status.value.outcome)

            val away = Rig(this, readiness = Readiness.Unavailable)
            away.controller.rotate()
            assertEquals(RotationOutcome.MacUnreachable, away.controller.status.value.outcome)

            val mismatched = Rig(this, readiness = Readiness.Locked, unlockAnswers = listOf(UnlockResult.KeyMismatch))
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
            val rig = Rig(this)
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
    fun aSecondRotationIsRefusedWhileTheNewKeyStillNeedsABackup() =
        runTest {
            val rig = Rig(this)
            rig.controller.rotate()
            assertTrue(rig.state.backupOwed)
            val active = rig.vault.active!!.copyOf()

            rig.controller.rotate()

            assertEquals(RotationOutcome.BackupOwed, rig.controller.status.value.outcome)
            assertEquals("no second request", 1, rig.rotation.rotateCalls.size)
            assertNull("no key minted", rig.vault.pending)
            assertArrayEquals("the only key is untouched", active, rig.vault.active)
            assertFalse("the section's button is off", rig.controller.status.value.rotateAllowed)
        }

    @Test
    fun aSecondRotationIsRefusedWhileOnlyTheConfirmIsOwed() =
        runTest {
            val rig = Rig(this)
            rig.state.confirmOwed = true

            rig.controller.rotate()

            assertEquals(RotationOutcome.ConfirmOwed, rig.controller.status.value.outcome)
            assertTrue(rig.rotation.rotateCalls.isEmpty())
        }

    @Test
    fun aConfirmOwedToTheSamePairedMacRefusesEvenWhenOffline() =
        runTest {
            val rig = Rig(this, peer = "mac-a", readiness = Readiness.Unavailable)
            rig.state.confirmOwed = true
            rig.state.owedPeer = "mac-a"

            rig.controller.rotate()

            assertEquals(RotationOutcome.ConfirmOwed, rig.controller.status.value.outcome)
            assertTrue(rig.rotation.rotateCalls.isEmpty())
        }

    @Test
    fun aConfirmOwedToAnotherMacDoesNotRefuseARotation() =
        runTest {
            val rig = Rig(this, peer = "mac-b")
            rig.state.confirmOwed = true
            rig.state.owedPeer = "mac-a"

            rig.controller.refresh()
            assertTrue("the button is on", rig.controller.status.value.rotateAllowed)
            rig.controller.rotate()

            assertEquals(1, rig.rotation.rotateCalls.size)
            assertEquals(RotationOutcome.Rotated, rig.controller.status.value.outcome)
        }

    @Test
    fun aBackupOwedRefusesWhicheverMacIsPaired() =
        runTest {
            val rig = Rig(this, peer = "mac-b")
            rig.state.backupOwed = true
            rig.state.confirmOwed = true
            rig.state.owedPeer = "mac-a"

            rig.controller.rotate()

            assertEquals(RotationOutcome.BackupOwed, rig.controller.status.value.outcome)
            assertTrue(rig.rotation.rotateCalls.isEmpty())
        }

    @Test
    fun aSecondRotationIsAllowedOnceTheBackupIsDoneAndTheConfirmSent() =
        runTest {
            val rig = Rig(this)
            rig.controller.rotate()
            backUp(rig)
            assertFalse(rig.state.backupOwed || rig.state.confirmOwed)
            assertEquals(1, rig.rotation.confirmCalls.size)
            assertTrue(rig.controller.status.value.rotateAllowed)

            rig.controller.rotate()

            assertEquals(RotationOutcome.Rotated, rig.controller.status.value.outcome)
            assertEquals(2, rig.rotation.rotateCalls.size)
        }

    @Test
    fun anOldPendingKeyTheMacHoldsIsPromotedInsteadOfRotatingAgain() =
        runTest {
            val rig = Rig(this, pending = ByteArray(32) { 55 }, probe = listOf(ProbeResult.Verified))

            rig.controller.rotate()

            assertEquals(RotationOutcome.Rotated, rig.controller.status.value.outcome)
            assertTrue(rig.state.backupOwed)
            assertTrue("the Mac keeps its copy until the backup", rig.rotation.confirmCalls.isEmpty())
            assertTrue("the confirm is owed", rig.state.confirmOwed)
            assertTrue("no new rotation", rig.rotation.rotateCalls.isEmpty())
            assertArrayEquals(ByteArray(32) { 55 }, rig.vault.active)
            assertNull(rig.vault.pending)
        }

    @Test
    fun anOldPendingKeyTheMacDoesNotHoldIsDiscardedThenRotationProceeds() =
        runTest {
            val rig =
                Rig(
                    this,
                    pending = ByteArray(32) { 55 },
                    probe = listOf(ProbeResult.KeyMismatch),
                )

            rig.controller.rotate()

            assertEquals(RotationOutcome.Rotated, rig.controller.status.value.outcome)
            assertEquals(1, rig.rotation.probeCalls.size)
            assertTrue("a probe never deletes", rig.rotation.confirmCalls.isEmpty())
            assertEquals(1, rig.rotation.rotateCalls.size)
            assertEquals(b64(rig.oldKey), rig.rotation.rotateCalls.single().first)
        }

    @Test
    fun anOldPendingKeyThatCannotBeResolvedBlocksANewRotation() =
        runTest {
            val rig = Rig(this, pending = ByteArray(32) { 55 }, probe = listOf(ProbeResult.Unknown))

            rig.controller.rotate()

            assertEquals(RotationOutcome.Unresolved, rig.controller.status.value.outcome)
            assertTrue(rig.rotation.rotateCalls.isEmpty())
            assertEquals("kept", 32, rig.vault.pending!!.size)
        }

    @Test
    fun backupDoneClearsTheOwedBackup() =
        runTest {
            val rig = Rig(this)
            rig.controller.rotate()
            backUp(rig)
            assertFalse(rig.state.backupOwed)
            assertFalse(rig.controller.status.value.backupOwed)
        }

    @Test
    fun resetClearsEveryFlagAndTheOutcome() =
        runTest {
            val rig = Rig(this, rotate = listOf(RotateResult.Unknown))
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
            val rig = Rig(this, pending = ByteArray(32) { 5 }, state = FakeRotationState(backupOwed = true))
            rig.controller.refresh()
            assertTrue(rig.controller.status.value.unresolved)
            assertTrue(rig.controller.status.value.backupOwed)
        }

    // --- Fix round 1: every crash, cancel and lost answer (issue #468 review) ---------------

    @Test
    fun theOwedFlagsAreWrittenBeforeTheRenameThatMakesTheNewKeyActive() =
        runTest {
            val rig = Rig(this)

            rig.controller.rotate()

            assertEquals(listOf("begin", "rotate", "owe", "promote"), rig.events)
            assertTrue(rig.state.backupOwed && rig.state.confirmOwed)
        }

    @Test
    fun aPromoteThatFailsAfterTheMacRotatedIsReportedHonestlyAndKeepsThePendingKey() =
        runTest {
            val rig = Rig(this)
            rig.vault.promoteHook = { error("rename failed") }

            rig.controller.rotate()

            assertEquals(RotationOutcome.PromoteFailed, rig.controller.status.value.outcome)
            assertTrue("still pending, so a probe can promote it later", rig.controller.status.value.unresolved)
            assertEquals(32, rig.vault.pending!!.size)
            assertArrayEquals("the old key is untouched", rig.oldKey, rig.vault.active)
            assertTrue("the backup nag stays: a harmless cost", rig.state.backupOwed)
        }

    @Test
    fun aCancelDuringThePromoteStillFinishesItAndRecordsTheOwedFlags() =
        runTest {
            val rig = Rig(this)
            rig.vault.promoteHook = { delay(1_000) }

            val call = launch { rig.controller.rotate() }
            testScheduler.runCurrent()
            testScheduler.advanceTimeBy(100)
            testScheduler.runCurrent()
            call.cancel()
            advanceUntilIdle()

            assertArrayEquals(ByteArray(32) { 101 }, rig.vault.active)
            assertNull(rig.vault.pending)
            assertTrue(rig.state.backupOwed)
        }

    @Test
    fun startRotationRunsInTheControllersScopeAndNeedsNoCaller() =
        runTest {
            val rig = Rig(this)
            rig.rotation.gate = CompletableDeferred()

            rig.controller.startRotation()
            assertTrue("busy at once, before any dispatch", rig.controller.status.value.inFlight)
            rig.controller.startRotation()
            advanceUntilIdle()
            rig.rotation.gate!!.complete(Unit)
            advanceUntilIdle()

            assertEquals(1, rig.rotation.rotateCalls.size)
            assertEquals(RotationOutcome.Rotated, rig.controller.status.value.outcome)
            assertArrayEquals(ByteArray(32) { 101 }, rig.vault.active)
        }

    @Test
    fun aPendingKeyOnAMacThatStaysUnlockedIsSettledByAskingIt() =
        runTest {
            val rig = Rig(this, pending = ByteArray(32) { 55 }, probe = listOf(ProbeResult.Verified))

            rig.controller.settlePending()

            assertArrayEquals(ByteArray(32) { 55 }, rig.vault.active)
            assertNull(rig.vault.pending)
            assertEquals(RotationOutcome.Rotated, rig.controller.status.value.outcome)
            assertTrue(rig.state.backupOwed)
            assertEquals(
                "only a probe, which deletes nothing",
                listOf("probe"),
                rig.events.filter { it == "probe" || it == "confirm" },
            )
            assertTrue("the confirm is owed until the backup", rig.state.confirmOwed)
            assertFalse(rig.controller.status.value.unresolved)

            backUp(rig)

            assertEquals("the real confirm follows the backup", 1, rig.rotation.confirmCalls.size)
            assertEquals(b64(rig.vault.active!!), rig.rotation.confirmCalls.single())
            assertFalse(rig.state.confirmOwed)
        }

    @Test
    fun settlingDiscardsAPendingKeyTheMacNeverHeldAndKeepsTheActiveOne() =
        runTest {
            val rig = Rig(this, pending = ByteArray(32) { 55 }, probe = listOf(ProbeResult.KeyMismatch))

            rig.controller.settlePending()

            assertTrue(rig.rotation.confirmCalls.isEmpty())
            assertNull(rig.vault.pending)
            assertArrayEquals(rig.oldKey, rig.vault.active)
            assertNull(rig.controller.status.value.outcome)
        }

    @Test
    fun settlingAsksNothingOfALockedUnreachableOrUnpairedMacOrWithNoPendingKey() =
        runTest {
            val pending = ByteArray(32) { 55 }
            for (
            rig in
            listOf(
                Rig(this, pending = pending, readiness = Readiness.Locked),
                Rig(this, pending = pending, readiness = Readiness.Unavailable),
                Rig(this, pending = pending, paired = false),
                Rig(this),
            )
            ) {
                rig.controller.settlePending()
                assertTrue(rig.rotation.confirmCalls.isEmpty() && rig.rotation.probeCalls.isEmpty())
            }
        }

    @Test
    fun aPendingKeyMadeForAnotherMacIsNeitherProvedNorDiscardedByThisOne() =
        runTest {
            val state = FakeRotationState(pendingPeer = "mac-a")
            val rig = Rig(this, pending = ByteArray(32) { 55 }, state = state, peer = "mac-b")

            rig.controller.rotate()

            assertEquals(RotationOutcome.OtherMacPending, rig.controller.status.value.outcome)
            assertTrue(rig.rotation.confirmCalls.isEmpty() && rig.rotation.probeCalls.isEmpty())
            assertTrue(rig.rotation.rotateCalls.isEmpty())
            assertEquals("kept", 32, rig.vault.pending!!.size)
            rig.controller.settlePending()
            assertEquals("kept", 32, rig.vault.pending!!.size)
        }

    @Test
    fun theNewPendingKeyIsRecordedForThePairedMac() =
        runTest {
            val rig = Rig(this, peer = "mac-a", rotate = listOf(RotateResult.Unknown))

            rig.controller.rotate()

            assertEquals("mac-a", rig.state.pendingPeer)
        }

    @Test
    fun aBackupOfAKeyThatIsNoLongerActiveDoesNotSettleTheOwedBackup() =
        runTest {
            val rig = Rig(this)
            rig.controller.rotate()

            rig.controller.backupDone(storeKeyDigest(rig.oldKey))
            advanceUntilIdle()

            assertTrue("a file of the old key is not a backup of the new one", rig.state.backupOwed)
            assertTrue(rig.rotation.confirmCalls.isEmpty())
        }

    @Test
    fun theStatusShowsFinishingDuringTheConfirmRetries() =
        runTest {
            val rig = Rig(this, confirm = listOf(ConfirmResult.Failed, ConfirmResult.Confirmed))
            rig.controller.rotate()

            rig.controller.backupDone(storeKeyDigest(rig.vault.active!!))
            testScheduler.runCurrent()
            assertTrue("button looks busy, not live", rig.controller.status.value.finishing)

            advanceUntilIdle()
            assertFalse(rig.controller.status.value.finishing)
        }

    @Test
    fun aReadinessProbeThatNeverAnswersEndsAtItsDeadline() =
        runTest {
            val rig = Rig(this, readinessGate = CompletableDeferred(), readinessTimeoutMs = 5_000)

            rig.controller.rotate()

            assertEquals(RotationOutcome.MacUnreachable, rig.controller.status.value.outcome)
            assertFalse(rig.controller.status.value.inFlight)
            assertTrue(rig.rotation.rotateCalls.isEmpty())
        }

    @Test
    fun anOwedConfirmWaitsWhileTheBackupIsOwed() =
        runTest {
            val rig = Rig(this, state = FakeRotationState(confirmOwed = true, backupOwed = true))

            rig.controller.resumeOwedConfirm()

            assertTrue(rig.rotation.confirmCalls.isEmpty())
            assertTrue(rig.state.confirmOwed)
        }

    // --- Fix round 2 ---------------------------------------------------------------------------

    @Test
    fun aPendingKeyReadsAsUnresolvedBeforeAnyRefresh() =
        runTest {
            val rig = Rig(this, pending = ByteArray(32) { 5 })

            advanceUntilIdle()

            assertTrue("no refresh was called", rig.controller.status.value.unresolved)
        }

    @Test
    fun onlyARunningRotationBlocksEraseUnpairAndRestore() {
        assertFalse(RotationStatus().destructiveBlocked)
        assertTrue(RotationStatus(inFlight = true).destructiveBlocked)
        assertFalse(RotationStatus(unresolved = true).destructiveBlocked)
        assertFalse(RotationStatus(finishing = true).destructiveBlocked)
        assertFalse(RotationStatus(backupOwed = true).destructiveBlocked)
    }

    @Test
    fun aPromotionRecordsTheMacThatRotatedWithTheOwedFlags() =
        runTest {
            val rig = Rig(this, peer = "mac-a")

            rig.controller.rotate()

            assertEquals("mac-a", rig.state.owedPeer)
        }

    @Test
    fun anOwedConfirmIsNotSentToAnotherMacAndStaysOwed() =
        runTest {
            val state = FakeRotationState(confirmOwed = true, backupOwed = false, owedPeer = "mac-a")
            val other = Rig(this, state = state, peer = "mac-b")

            other.controller.resumeOwedConfirm()

            assertTrue(other.rotation.confirmCalls.isEmpty())
            assertTrue("the obligation survives the other pairing", state.confirmOwed)
            val same = Rig(this, state = state, peer = "mac-a")
            same.controller.resumeOwedConfirm()
            assertEquals(1, same.rotation.confirmCalls.size)
            assertFalse(state.confirmOwed)
        }

    @Test
    fun resetForgetsTheOwedMacToo() =
        runTest {
            val rig = Rig(this, state = FakeRotationState(owedPeer = "mac-a"))

            rig.controller.reset()

            assertNull(rig.state.owedPeer)
        }
}
