// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Base64

@OptIn(ExperimentalCoroutinesApi::class)
class StoreKeyDelivererTest {
    private class FakeVault(
        var key: ByteArray = ByteArray(32) { 9 },
        private val fail: Boolean = false,
    ) : KeyVault {
        var creations = 0

        override suspend fun loadOrCreateStoreKey(): ByteArray {
            creations++
            if (fail) error("store key file is unreadable")
            return key
        }

        override suspend fun install(key: ByteArray) = error("delivery never installs a key")

        // True after an Erase everything: no key on disk. A read must not mint one.
        var erased = false

        // Held closed to stop a read between the Mac's answer and the hold being set.
        var peekGate: CompletableDeferred<Unit>? = null

        override suspend fun peekStoreKey(): ByteArray? {
            peekGate?.await()
            return if (erased) null else key
        }
    }

    private class FakeUnlockClient(
        private val readiness: Readiness,
        private val result: UnlockResult = UnlockResult.Unlocked,
    ) : StoreUnlockClient {
        var deliveredKey: String? = null
        var probes = 0
        var unlocks = 0

        override suspend fun readiness(): Readiness {
            probes++
            return readiness
        }

        override suspend fun unlock(keyB64: String): UnlockResult {
            unlocks++
            deliveredKey = keyB64
            return result
        }
    }

    @Test
    fun lockedMacDeliversTheBase64Key() =
        runBlocking {
            val vault = FakeVault()
            val client = FakeUnlockClient(Readiness.Locked)

            val outcome = StoreKeyDeliverer(vault, client).ensureUnlocked()

            assertEquals(Outcome.Delivered, outcome)
            assertEquals(Base64.getEncoder().encodeToString(ByteArray(32) { 9 }), client.deliveredKey)
        }

    @Test
    fun readyMacIsANoOpAndNeverTouchesTheKey() =
        runBlocking {
            val vault = FakeVault()
            val client = FakeUnlockClient(Readiness.Ready)

            val outcome = StoreKeyDeliverer(vault, client).ensureUnlocked()

            assertEquals(Outcome.AlreadyUnlocked, outcome)
            assertEquals("the key is never read when not locked", 0, vault.creations)
            assertEquals(null, client.deliveredKey)
        }

    @Test
    fun unavailableMacIsANoOp() =
        runBlocking {
            val vault = FakeVault()
            val client = FakeUnlockClient(Readiness.Unavailable)

            val outcome = StoreKeyDeliverer(vault, client).ensureUnlocked()

            assertEquals(Outcome.NotLocked, outcome)
            assertEquals(0, vault.creations)
        }

    @Test
    fun aFailedUnlockPostIsReportedFailed() =
        runBlocking {
            val outcome =
                StoreKeyDeliverer(FakeVault(), FakeUnlockClient(Readiness.Locked, UnlockResult.Failed)).ensureUnlocked()

            assertEquals(Outcome.Failed, outcome)
        }

    @Test
    fun aVaultThatCannotProvideTheKeyIsReportedFailedNotThrown() =
        runBlocking {
            val outcome =
                StoreKeyDeliverer(FakeVault(fail = true), FakeUnlockClient(Readiness.Locked)).ensureUnlocked()

            assertEquals(Outcome.Failed, outcome)
        }

    @Test
    fun aProbeThatHangsPastTheDeadlineIsNotLocked() =
        runTest {
            val slow =
                object : StoreUnlockClient {
                    override suspend fun readiness(): Readiness {
                        delay(60_000)
                        return Readiness.Locked
                    }

                    override suspend fun unlock(keyB64: String) = UnlockResult.Unlocked
                }
            val outcome = StoreKeyDeliverer(FakeVault(), slow, timeoutMillis = 15_000).ensureUnlocked()
            assertEquals(Outcome.NotLocked, outcome)
        }

    @Test
    fun concurrentCallsUnlockOnlyOnce() =
        runTest {
            val client =
                object : StoreUnlockClient {
                    var unlocks = 0
                    private var unlocked = false

                    override suspend fun readiness() = if (unlocked) Readiness.Ready else Readiness.Locked

                    override suspend fun unlock(keyB64: String): UnlockResult {
                        unlocks++
                        unlocked = true
                        return UnlockResult.Unlocked
                    }
                }
            val deliverer = StoreKeyDeliverer(FakeVault(), client)

            val outcomes = awaitAll(async { deliverer.ensureUnlocked() }, async { deliverer.ensureUnlocked() })

            assertEquals("the mutex serializes, so the epoch is bumped once, not twice", 1, client.unlocks)
            assertTrue("one caller delivered", outcomes.contains(Outcome.Delivered))
            assertTrue("the other saw it already unlocked", outcomes.contains(Outcome.AlreadyUnlocked))
        }

    @Test
    fun aKeyMismatchIsReportedAndFlagged() =
        runBlocking {
            val deliverer = StoreKeyDeliverer(FakeVault(), FakeUnlockClient(Readiness.Locked, UnlockResult.KeyMismatch))

            assertEquals(Outcome.KeyMismatch, deliverer.ensureUnlocked())
            assertTrue(deliverer.keyMismatch.value)
        }

    @Test
    fun aMismatchStopsRedeliveryOnLaterPolls() =
        runBlocking {
            val client = FakeUnlockClient(Readiness.Locked, UnlockResult.KeyMismatch)
            val deliverer = StoreKeyDeliverer(FakeVault(), client)

            deliverer.ensureUnlocked()
            val later = List(3) { deliverer.ensureUnlocked() }

            assertEquals(List(3) { Outcome.KeyMismatch }, later)
            assertEquals("one probe and one POST, ever", 1, client.unlocks)
            assertEquals(1, client.probes)
        }

    @Test
    fun redeliverClearsTheFlagAndTriesExactlyOnceMore() =
        runBlocking {
            val client = FakeUnlockClient(Readiness.Locked, UnlockResult.KeyMismatch)
            val deliverer = StoreKeyDeliverer(FakeVault(), client)
            deliverer.ensureUnlocked()

            val outcome = deliverer.redeliver()

            assertEquals("the Mac still disagrees, so it flags again", Outcome.KeyMismatch, outcome)
            assertEquals(2, client.unlocks)
            deliverer.ensureUnlocked()
            assertEquals("and stays quiet afterwards", 2, client.unlocks)
        }

    @Test
    fun redeliverWithANewKeyUnlocksAndClearsTheFlag() =
        runBlocking {
            var result = UnlockResult.KeyMismatch
            val client =
                object : StoreUnlockClient {
                    override suspend fun readiness() = Readiness.Locked

                    override suspend fun unlock(keyB64: String) = result
                }
            val deliverer = StoreKeyDeliverer(FakeVault(), client)
            deliverer.ensureUnlocked()
            assertTrue(deliverer.keyMismatch.value)

            result = UnlockResult.Unlocked
            val outcome = deliverer.redeliver()

            assertEquals(Outcome.Delivered, outcome)
            assertEquals(false, deliverer.keyMismatch.value)
        }

    @Test
    fun anOrdinaryFailureStillRetriesOnTheNextPoll() =
        runBlocking {
            val client = FakeUnlockClient(Readiness.Locked, UnlockResult.Failed)
            val deliverer = StoreKeyDeliverer(FakeVault(), client)

            assertEquals(Outcome.Failed, deliverer.ensureUnlocked())
            assertEquals(Outcome.Failed, deliverer.ensureUnlocked())

            assertEquals(2, client.unlocks)
            assertEquals(false, deliverer.keyMismatch.value)
        }

    private fun mismatchingClient() = FakeUnlockClient(Readiness.Locked, UnlockResult.KeyMismatch)

    @Test
    fun aHoldDoesNotSurviveAReplacedMac() =
        runBlocking {
            var peer: String? = "mac-a"
            val client = mismatchingClient()
            val deliverer = StoreKeyDeliverer(FakeVault(), client, peerId = { peer })
            deliverer.ensureUnlocked()
            assertTrue(deliverer.keyMismatch.value)

            peer = "mac-b"
            deliverer.revalidate()

            assertEquals("the hold was for mac-a, not mac-b", false, deliverer.keyMismatch.value)
            deliverer.ensureUnlocked()
            assertEquals("mac-b is offered the key", 2, client.unlocks)
        }

    @Test
    fun aHoldDoesNotSurviveAChangedKey() =
        runBlocking {
            val vault = FakeVault()
            val client = mismatchingClient()
            val deliverer = StoreKeyDeliverer(vault, client, peerId = { "mac-a" })
            deliverer.ensureUnlocked()

            vault.key = ByteArray(32) { 7 }
            val outcome = deliverer.ensureUnlocked()

            assertEquals("the new key is offered, and the Mac refuses it too", Outcome.KeyMismatch, outcome)
            assertEquals(2, client.unlocks)
        }

    @Test
    fun aHoldForTheSamePeerAndKeyStillHolds() =
        runBlocking {
            val client = mismatchingClient()
            val deliverer = StoreKeyDeliverer(FakeVault(), client, peerId = { "mac-a" })
            deliverer.ensureUnlocked()
            deliverer.revalidate()

            assertTrue(deliverer.keyMismatch.value)
            deliverer.ensureUnlocked()
            assertEquals(1, client.unlocks)
        }

    @Test
    fun aRefusalThatLandsAfterThePeerChangedIsNotHeld() =
        runTest {
            var peer: String? = "mac-a"
            val release = CompletableDeferred<UnlockResult>()
            val entered = CompletableDeferred<Unit>()
            val client =
                object : StoreUnlockClient {
                    override suspend fun readiness() = Readiness.Locked

                    override suspend fun unlock(keyB64: String): UnlockResult {
                        entered.complete(Unit)
                        return release.await()
                    }
                }
            val deliverer = StoreKeyDeliverer(FakeVault(), client, peerId = { peer })

            val inFlight = async { deliverer.ensureUnlocked() }
            entered.await()
            peer = null
            deliverer.forgetMismatch()
            release.complete(UnlockResult.KeyMismatch)
            inFlight.await()

            assertEquals("the 409 was for a Mac that is gone", false, deliverer.keyMismatch.value)
        }

    @Test
    fun aRefusalThatLandsAfterTheKeyChangedIsNotHeld() =
        runTest {
            val vault = FakeVault()
            val release = CompletableDeferred<UnlockResult>()
            val entered = CompletableDeferred<Unit>()
            val client =
                object : StoreUnlockClient {
                    override suspend fun readiness() = Readiness.Locked

                    override suspend fun unlock(keyB64: String): UnlockResult {
                        entered.complete(Unit)
                        return release.await()
                    }
                }
            val deliverer = StoreKeyDeliverer(vault, client, peerId = { "mac-a" })

            val inFlight = async { deliverer.ensureUnlocked() }
            entered.await()
            vault.key = ByteArray(32) { 5 }
            release.complete(UnlockResult.KeyMismatch)
            inFlight.await()

            assertEquals("the 409 was for the old key", false, deliverer.keyMismatch.value)
        }

    @Test
    fun aLateRefusalAfterEraseDoesNotMintAKeyOrSetAHold() =
        runTest {
            val vault = FakeVault()
            val release = CompletableDeferred<UnlockResult>()
            val entered = CompletableDeferred<Unit>()
            val client =
                object : StoreUnlockClient {
                    override suspend fun readiness() = Readiness.Locked

                    override suspend fun unlock(keyB64: String): UnlockResult {
                        entered.complete(Unit)
                        return release.await()
                    }
                }
            val deliverer = StoreKeyDeliverer(vault, client, peerId = { "mac-a" })

            val inFlight = async { deliverer.ensureUnlocked() }
            entered.await()
            vault.erased = true
            release.complete(UnlockResult.KeyMismatch)
            inFlight.await()

            assertEquals("only the delivery's own read may create", 1, vault.creations)
            assertEquals(false, deliverer.keyMismatch.value)
        }

    @Test
    fun revalidatingAnErasedVaultNeverMintsAKey() =
        runBlocking {
            val vault = FakeVault()
            val deliverer = StoreKeyDeliverer(vault, mismatchingClient(), peerId = { "mac-a" })
            deliverer.ensureUnlocked()
            assertEquals(1, vault.creations)

            vault.erased = true
            deliverer.revalidate()

            assertEquals(1, vault.creations)
            assertEquals("a hold for a key that is gone no longer stands", false, deliverer.keyMismatch.value)
        }

    @Test
    fun anUnpairThatLandsWhileTheRefusalIsBeingCheckedLeavesNoHold() =
        runTest {
            val vault = FakeVault()
            val deliverer = StoreKeyDeliverer(vault, mismatchingClient(), peerId = { "mac-a" })
            val gate = CompletableDeferred<Unit>()

            // The answer is in; the check of the current key is mid-read when Unpair finishes.
            val inFlight =
                async {
                    vault.peekGate = gate
                    deliverer.ensureUnlocked()
                }
            testScheduler.advanceUntilIdle()
            deliverer.forgetMismatch()
            gate.complete(Unit)
            inFlight.await()

            assertEquals(false, deliverer.keyMismatch.value)
        }

    @Test
    fun aRestoreDuringAnInFlightDeliveryDeliversTheNewKeyAndTheLateRefusalIsIgnored() =
        runTest {
            val vault = FakeVault()
            val release = CompletableDeferred<UnlockResult>()
            val entered = CompletableDeferred<Unit>()
            val offered = mutableListOf<String>()
            val client =
                object : StoreUnlockClient {
                    override suspend fun readiness() = Readiness.Locked

                    override suspend fun unlock(keyB64: String): UnlockResult {
                        offered += keyB64
                        if (offered.size == 1) {
                            entered.complete(Unit)
                            return release.await()
                        }
                        return UnlockResult.Unlocked
                    }
                }
            val deliverer = StoreKeyDeliverer(vault, client, peerId = { "mac-a" })
            val k1 = Base64.getEncoder().encodeToString(ByteArray(32) { 9 })
            val k2 = Base64.getEncoder().encodeToString(ByteArray(32) { 3 })

            val first = async { deliverer.ensureUnlocked() }
            entered.await()
            vault.key = ByteArray(32) { 3 }
            val restored = async { deliverer.redeliver() }
            release.complete(UnlockResult.KeyMismatch)
            first.await()
            val outcome = restored.await()

            assertEquals(Outcome.Delivered, outcome)
            assertEquals(listOf(k1, k2), offered)
            assertEquals(false, deliverer.keyMismatch.value)
        }
}
