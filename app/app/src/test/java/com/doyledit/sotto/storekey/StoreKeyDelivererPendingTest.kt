// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

class StoreKeyDelivererPendingTest {
    private val oldKey = ByteArray(32) { 1 }
    private val pendingKey = ByteArray(32) { 2 }

    private fun rig(
        answers: List<UnlockResult>,
        pending: ByteArray? = pendingKey,
    ): Triple<StoreKeyDeliverer, RotatingFakeVault, Pair<ScriptedUnlockClient, IntArray>> {
        val vault = RotatingFakeVault(active = oldKey.copyOf(), pending = pending?.copyOf())
        val client = ScriptedUnlockClient(Readiness.Locked, answers.toMutableList())
        val promoted = IntArray(1)
        val deliverer = StoreKeyDeliverer(vault, client, owePromotion = { promoted[0]++ })
        return Triple(deliverer, vault, client to promoted)
    }

    @Test
    fun aMismatchOnTheActiveKeyTriesThePendingKeyOnceAndPromotesIt() =
        runBlocking {
            val (deliverer, vault, extra) = rig(listOf(UnlockResult.KeyMismatch, UnlockResult.Unlocked))

            val outcome = deliverer.ensureUnlocked()

            assertEquals(Outcome.Delivered, outcome)
            assertEquals(listOf(b64(oldKey), b64(pendingKey)), extra.first.offered)
            assertArrayEquals(pendingKey, vault.active)
            assertEquals(null, vault.pending)
            assertEquals("the owed confirm and backup are recorded", 1, extra.second[0])
            assertFalse(deliverer.keyMismatch.value)
        }

    @Test
    fun whenThePendingKeyIsRefusedTooItIsDiscardedAndTheMismatchIsHeld() =
        runBlocking {
            val (deliverer, vault, extra) = rig(listOf(UnlockResult.KeyMismatch, UnlockResult.KeyMismatch))

            val outcome = deliverer.ensureUnlocked()

            assertEquals(Outcome.KeyMismatch, outcome)
            assertEquals(2, extra.first.offered.size)
            assertEquals(null, vault.pending)
            assertArrayEquals("the active key is never deleted", oldKey, vault.active)
            assertTrue(deliverer.keyMismatch.value)
            assertEquals(0, extra.second[0])
            deliverer.ensureUnlocked()
            assertEquals("held, so no further offers", 2, extra.first.offered.size)
        }

    @Test
    fun aFailedPendingAttemptKeepsThePendingKeyAndHoldsNothing() =
        runBlocking {
            val (deliverer, vault, extra) = rig(listOf(UnlockResult.KeyMismatch, UnlockResult.Failed))

            assertEquals(Outcome.Failed, deliverer.ensureUnlocked())

            assertNotNull(vault.pending)
            assertFalse(deliverer.keyMismatch.value)
            assertEquals(0, extra.second[0])
        }

    @Test
    fun withNoPendingKeyAMismatchIsOfferedOnce() =
        runBlocking {
            val (deliverer, _, extra) = rig(listOf(UnlockResult.KeyMismatch), pending = null)

            assertEquals(Outcome.KeyMismatch, deliverer.ensureUnlocked())

            assertEquals(1, extra.first.offered.size)
        }

    @Test
    fun exclusiveRunsUnderTheDeliveryLock() =
        runBlocking {
            val (deliverer, _, _) = rig(emptyList())
            assertEquals(5, deliverer.exclusive { 5 })
        }

    @Test
    fun theOwedFlagsAreRecordedBeforeThePromotionAndSurviveACancelDuringIt() =
        runBlocking {
            val events = mutableListOf<String>()
            val vault = RotatingFakeVault(active = oldKey.copyOf(), pending = pendingKey.copyOf(), events = events)
            vault.promoteHook = { delay(200) }
            val answers = mutableListOf(UnlockResult.KeyMismatch, UnlockResult.Unlocked)
            val client = ScriptedUnlockClient(Readiness.Locked, answers)
            val deliverer = StoreKeyDeliverer(vault, client, owePromotion = { events += "owe" })

            val call = launch { deliverer.ensureUnlocked() }
            while (!events.contains("owe")) delay(5)
            call.cancel()
            call.join()

            assertEquals(listOf("owe", "promote"), events)
            assertArrayEquals(pendingKey, vault.active)
        }

    @Test
    fun aPendingKeyMadeForAnotherMacIsNotOfferedToThisOne() =
        runBlocking {
            val vault = RotatingFakeVault(active = oldKey.copyOf(), pending = pendingKey.copyOf())
            val client = ScriptedUnlockClient(Readiness.Locked, mutableListOf(UnlockResult.KeyMismatch))
            val deliverer = StoreKeyDeliverer(vault, client, peerId = { "mac-b" }, pendingPeer = { "mac-a" })

            assertEquals(Outcome.KeyMismatch, deliverer.ensureUnlocked())

            assertEquals("only the active key was offered", listOf(b64(oldKey)), client.offered)
            assertNotNull("not discarded by another Mac's refusal", vault.pending)
        }
}
