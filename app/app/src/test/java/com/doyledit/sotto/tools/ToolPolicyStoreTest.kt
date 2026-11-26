// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.emptyPreferences
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.core.stringSetPreferencesKey
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.emitAll
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.io.IOException
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

/**
 * The DataStore-backed tool policy mirror (docs/specs/tools.md section 4.1): its edits
 * survive a relaunch, its synchronous veto reflects the persisted set, and every edit is
 * written through to the Mac authority. Runs against a real Preferences DataStore over a
 * temp file (no Android runtime needed) on real dispatchers, mirroring the app's other
 * `runBlocking` transport tests.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ToolPolicyStoreTest {
    @get:Rule
    val tmp = TemporaryFolder()

    private fun dataStore(
        file: File,
        scope: CoroutineScope,
    ): DataStore<Preferences> = PreferenceDataStoreFactory.create(scope = scope) { file }

    private fun policyFile(): File = File(tmp.newFolder(), "tool_policy.preferences_pb")

    @Test
    fun persistsAnEnabledToolAcrossRelaunch() =
        runBlocking {
            val file = policyFile()

            val job1 = SupervisorJob()
            val scope1 = CoroutineScope(job1 + Dispatchers.IO)
            val store1 = ToolPolicyStore(dataStore(file, scope1), scope1)
            store1.setEnabled("send_sms", true)
            // Release the file lock so a second "launch" can open the same DataStore.
            job1.cancelAndJoin()

            // Relaunch: a fresh store over the same file must see the persisted toggle.
            val job2 = SupervisorJob()
            val scope2 = CoroutineScope(job2 + Dispatchers.IO)
            val store2 = ToolPolicyStore(dataStore(file, scope2), scope2)
            withTimeout(30_000) { store2.enabledTools.first { "send_sms" in it } }
            assertTrue(store2.isEnabled("send_sms"))
            assertFalse(store2.isEnabled("place_call"))
            job2.cancelAndJoin()
        }

    @Test
    fun disablingRemovesTheTool() =
        runBlocking {
            val job = SupervisorJob()
            val scope = CoroutineScope(job + Dispatchers.IO)
            val store = ToolPolicyStore(dataStore(policyFile(), scope), scope)

            store.setEnabled("set_timer", true)
            withTimeout(30_000) { store.enabledTools.first { "set_timer" in it } }
            store.setEnabled("set_timer", false)
            withTimeout(30_000) { store.enabledTools.first { "set_timer" !in it } }

            assertFalse(store.isEnabled("set_timer"))
            job.cancelAndJoin()
        }

    @Test
    fun writesEachEditThroughToTheMac() =
        runBlocking {
            val writes = CopyOnWriteArrayList<Pair<String, Boolean>>()
            val job = SupervisorJob()
            val scope = CoroutineScope(job + Dispatchers.IO)
            val store =
                ToolPolicyStore(
                    dataStore(policyFile(), scope),
                    scope,
                    writeThrough = { toggle -> writes.add(toggle.tool to toggle.enabled) },
                )

            store.setEnabled("send_sms", true)
            store.setEnabled("send_sms", false)

            assertEquals(listOf("send_sms" to true, "send_sms" to false), writes.toList())
            job.cancelAndJoin()
        }

    @Test
    fun writeThroughFailureKeepsTheLocalEdit() =
        runBlocking {
            val job = SupervisorJob()
            val scope = CoroutineScope(job + Dispatchers.IO)
            val store =
                ToolPolicyStore(
                    dataStore(policyFile(), scope),
                    scope,
                    writeThrough = { _ -> error("the link is down") },
                )

            // A write-through failure must not lose the optimistic local edit.
            store.setEnabled("calendar_read", true)
            withTimeout(30_000) { store.enabledTools.first { "calendar_read" in it } }
            assertTrue(store.isEnabled("calendar_read"))
            job.cancelAndJoin()
        }

    @Test
    fun migrationStampsOnlyEnabledTools() =
        runBlocking {
            val file = policyFile()
            val job = SupervisorJob()
            val scope = CoroutineScope(job + Dispatchers.IO)
            val ds = dataStore(file, scope)
            // The previous release stored only a set of enabled ids.
            ds.edit { it[stringSetPreferencesKey("enabled_tools")] = setOf("send_sms", "set_timer") }

            val store = ToolPolicyStore(ds, scope, now = { 1_000L })
            withTimeout(30_000) { store.toggles.first { it.isNotEmpty() } }

            assertEquals(
                mapOf(
                    "send_sms" to ToolToggle("send_sms", true, 1_000L, "default"),
                    "set_timer" to ToolToggle("set_timer", true, 1_000L, "default"),
                ),
                store.toggles.value,
            )
            assertNull(store.toggles.value["place_call"])
            assertTrue(store.isEnabled("send_sms"))
            job.cancelAndJoin()
        }

    @Test
    fun setEnabledStampsNow() =
        runBlocking {
            var clock = 10L
            val job = SupervisorJob()
            val scope = CoroutineScope(job + Dispatchers.IO)
            val store = ToolPolicyStore(dataStore(policyFile(), scope), scope, now = { clock })

            store.setEnabled("send_sms", true)
            withTimeout(30_000) { store.toggles.first { it["send_sms"]?.updatedAt == 10L } }
            clock = 20L
            store.setEnabled("send_sms", false)
            val toggle = withTimeout(30_000) { store.toggles.first { it["send_sms"]?.updatedAt == 20L } }["send_sms"]

            assertEquals(ToolToggle("send_sms", false, 20L, "default"), toggle)
            assertFalse(store.isEnabled("send_sms"))
            job.cancelAndJoin()
        }

    @Test
    fun applyRemoteDoesNotWriteThrough() =
        runBlocking {
            val writes = CopyOnWriteArrayList<ToolToggle>()
            val job = SupervisorJob()
            val scope = CoroutineScope(job + Dispatchers.IO)
            val store =
                ToolPolicyStore(dataStore(policyFile(), scope), scope, writeThrough = { writes.add(it) })

            store.applyRemote(ToolToggle("place_call", true, 77L, "always"))
            withTimeout(30_000) { store.toggles.first { "place_call" in it } }

            assertTrue(writes.isEmpty())
            assertTrue(store.isEnabled("place_call"))
            assertEquals(ToolToggle("place_call", true, 77L, "always"), store.toggles.value["place_call"])
            job.cancelAndJoin()
        }

    @Test
    fun writeThroughCarriesTheStoredConfirm() =
        runBlocking {
            val writes = CopyOnWriteArrayList<ToolToggle>()
            val job = SupervisorJob()
            val scope = CoroutineScope(job + Dispatchers.IO)
            val store =
                ToolPolicyStore(
                    dataStore(policyFile(), scope),
                    scope,
                    writeThrough = { writes.add(it) },
                    now = { 5L },
                )
            store.applyRemote(ToolToggle("place_call", false, 1L, "never"))

            store.setEnabled("place_call", true)

            assertEquals(listOf(ToolToggle("place_call", true, 5L, "never")), writes.toList())
            job.cancelAndJoin()
        }

    @Test
    fun togglesSurviveRelaunch() =
        runBlocking {
            val file = policyFile()
            val job1 = SupervisorJob()
            val scope1 = CoroutineScope(job1 + Dispatchers.IO)
            ToolPolicyStore(dataStore(file, scope1), scope1, now = { 3L }).setEnabled("send_sms", false)
            job1.cancelAndJoin()

            val job2 = SupervisorJob()
            val scope2 = CoroutineScope(job2 + Dispatchers.IO)
            val store2 = ToolPolicyStore(dataStore(file, scope2), scope2)
            withTimeout(30_000) { store2.toggles.first { it.isNotEmpty() } }

            // A tool turned off is remembered as off, distinct from one never touched.
            assertEquals(ToolToggle("send_sms", false, 3L, "default"), store2.toggles.value["send_sms"])
            assertNull(store2.toggles.value["place_call"])
            job2.cancelAndJoin()
        }

    @Test
    fun aMalformedStoredEntryIsSkippedAndTheRestStillLoad() =
        runBlocking {
            val job = SupervisorJob()
            val scope = CoroutineScope(job + Dispatchers.IO)
            val ds = dataStore(policyFile(), scope)
            ds.edit {
                it[stringPreferencesKey("tool_toggles")] =
                    """{"a":{"enabled":{"x":1},"updated_at":1,"confirm":"never"},""" +
                    """"b":{"enabled":true,"updated_at":[2],"confirm":"never"},""" +
                    """"c":{"enabled":true,"updated_at":3,"confirm":null},""" +
                    """"d":{"enabled":true,"updated_at":4,"confirm":"bogus"},""" +
                    """"e":{"enabled":true,"updated_at":5,"confirm":{"k":1}},""" +
                    """"f":7,"g":{"enabled":true,"updated_at":6,"confirm":"always"}}"""
            }

            val store = ToolPolicyStore(ds, scope)
            withTimeout(30_000) { store.toggles.first { it.isNotEmpty() } }

            assertEquals(setOf("c", "d", "e", "g"), store.toggles.value.keys)
            assertEquals("default", store.toggles.value["c"]?.confirm)
            assertEquals("default", store.toggles.value["d"]?.confirm)
            assertEquals("default", store.toggles.value["e"]?.confirm)
            assertEquals("always", store.toggles.value["g"]?.confirm)
            job.cancelAndJoin()
        }

    @Test
    fun aFailedMigrationStillStartsReading() =
        runBlocking {
            val job = SupervisorJob()
            val scope = CoroutineScope(job + Dispatchers.IO)
            val real = dataStore(policyFile(), scope)
            real.edit { it[stringPreferencesKey("tool_toggles")] = """{"a":{"enabled":true,"updated_at":1}}""" }
            val failures = CopyOnWriteArrayList<Throwable>()
            val flaky =
                object : DataStore<Preferences> {
                    var first = true
                    override val data: Flow<Preferences> = real.data

                    override suspend fun updateData(transform: suspend (t: Preferences) -> Preferences): Preferences {
                        if (first) {
                            first = false
                            throw IOException("disk full")
                        }
                        return real.updateData(transform)
                    }
                }

            val store = ToolPolicyStore(flaky, scope, onMigrationFailure = { failures.add(it) })
            withTimeout(30_000) { store.toggles.first { it.isNotEmpty() } }

            assertTrue(store.isEnabled("a"))
            assertEquals(1, failures.size)
            job.cancelAndJoin()
        }

    @Test
    fun setEnabledNeverStampsBehindTheStoredEdit() =
        runBlocking {
            val job = SupervisorJob()
            val scope = CoroutineScope(job + Dispatchers.IO)
            val store = ToolPolicyStore(dataStore(policyFile(), scope), scope, now = { 500L })
            // A Mac edit stamped by a clock running ahead of this phone's.
            store.applyRemote(ToolToggle("send_sms", true, 1_000L, "always"))

            store.setEnabled("send_sms", false)
            val toggle = withTimeout(30_000) { store.toggles.first { it["send_sms"]?.enabled == false } }["send_sms"]

            // The local edit replaces what the user was looking at, so it must win LWW.
            assertEquals(ToolToggle("send_sms", false, 1_001L, "always"), toggle)
            job.cancelAndJoin()
        }

    /**
     * DataStore before 1.3.0 could leave `data` collectors on a stale value for good when an
     * edit landed while the first read was still in flight, which froze [ToolPolicyStore.toggles]
     * and the synchronous veto. This fires many first-moment edits at once so the interleaving
     * shows up reliably (red on DataStore 1.1.1). A store counts as stuck only when the file
     * holds the last edit and the snapshot is still stale after two waits, so a merely slow
     * host cannot fail it. A file that does not hold the last edit is a different bug (a lost
     * write) and fails separately.
     */
    @Test
    fun editsDuringStartupAlwaysReachTheSnapshot() =
        runBlocking {
            val stuck = AtomicInteger()
            val lostWrite = AtomicInteger()
            coroutineScope {
                repeat(STRESS_WORKERS) {
                    launch(Dispatchers.Default) {
                        repeat(STRESS_STORES) {
                            val job = SupervisorJob()
                            val scope = CoroutineScope(job + Dispatchers.IO)
                            val store = ToolPolicyStore(dataStore(policyFile(), scope), scope, now = { 500L })
                            store.setEnabled("send_sms", true)
                            store.setEnabled("send_sms", false)
                            val caughtUp =
                                suspend {
                                    withTimeoutOrNull(STRESS_WAIT_MILLIS) {
                                        store.toggles.first { it["send_sms"]?.enabled == false }
                                    } != null
                                }
                            val fileHoldsLastEdit = store.current()["send_sms"]?.enabled == false
                            if (!fileHoldsLastEdit) {
                                lostWrite.incrementAndGet()
                            } else if (!caughtUp() && !caughtUp()) {
                                stuck.incrementAndGet()
                            }
                            job.cancelAndJoin()
                        }
                    }
                }
            }
            assertEquals("stores whose file lost the last edit (a write bug)", 0, lostWrite.get())
            assertEquals("stores whose snapshot never caught up with the last edit", 0, stuck.get())
        }

    @Test
    fun twoEditsInOneMillisecondDoNotTie() =
        runBlocking {
            val writes = CopyOnWriteArrayList<ToolToggle>()
            val job = SupervisorJob()
            val scope = CoroutineScope(job + Dispatchers.IO)
            val store =
                ToolPolicyStore(dataStore(policyFile(), scope), scope, writeThrough = { writes.add(it) }, now = { 10L })

            store.setEnabled("set_timer", true)
            store.setEnabled("set_timer", false)

            assertEquals(listOf(10L, 11L), writes.map { it.updatedAt })
            job.cancelAndJoin()
        }

    @Test
    fun applyRemoteSkipsAToggleTheGuardRefuses() =
        runBlocking {
            val job = SupervisorJob()
            val scope = CoroutineScope(job + Dispatchers.IO)
            val store = ToolPolicyStore(dataStore(policyFile(), scope), scope, now = { 50L })
            store.setEnabled("send_sms", true)

            val applied =
                store.applyRemote(ToolToggle("send_sms", false, 40L)) { stored ->
                    stored == null || stored.updatedAt < 40L
                }

            assertFalse(applied)
            assertEquals(ToolToggle("send_sms", true, 50L), store.current()["send_sms"])
            job.cancelAndJoin()
        }

    @Test
    fun aFailedReadRetriesAndKeepsTheVetoAlive() =
        runBlocking {
            val job = SupervisorJob()
            val scope = CoroutineScope(job + Dispatchers.IO)
            val real = dataStore(policyFile(), scope)
            real.edit { it[stringPreferencesKey("tool_toggles")] = """{"a":{"enabled":true,"updated_at":1}}""" }
            val failures = CopyOnWriteArrayList<Throwable>()
            // Read on the store's collector thread and set by the same flow, so it is atomic.
            val failed = AtomicBoolean(false)
            val flaky =
                object : DataStore<Preferences> {
                    override val data: Flow<Preferences> =
                        flow {
                            if (failed.compareAndSet(false, true)) {
                                throw IOException("transient read error")
                            }
                            emitAll(real.data)
                        }

                    override suspend fun updateData(transform: suspend (t: Preferences) -> Preferences): Preferences =
                        real.updateData(transform)
                }

            val store =
                ToolPolicyStore(flaky, scope, onReadFailure = { failures.add(it) })
            withTimeout(30_000) { store.toggles.first { it.isNotEmpty() } }
            assertTrue(store.isEnabled("a"))

            // The collector is still live after the failure, so a later edit still reaches the veto.
            store.setEnabled("b", true)
            withTimeout(30_000) { store.enabledTools.first { "b" in it } }
            assertTrue(store.isEnabled("b"))
            assertEquals(1, failures.size)
            job.cancelAndJoin()
        }

    @Test
    fun aReadFailureAfterASuccessWaitsTheBasePauseAgain() =
        runTest {
            val state = MutableStateFlow(emptyPreferences())
            var subscriptions = 0
            var failFirst = true
            val laterFailure = Channel<Unit>(Channel.UNLIMITED)
            val flaky =
                object : DataStore<Preferences> {
                    override val data: Flow<Preferences> =
                        flow {
                            subscriptions += 1
                            if (failFirst) {
                                failFirst = false
                                throw IOException("first read")
                            }
                            emit(state.value)
                            laterFailure.receive()
                            throw IOException("a later read")
                        }

                    override suspend fun updateData(transform: suspend (t: Preferences) -> Preferences): Preferences =
                        transform(state.value).also { state.value = it }
                }
            ToolPolicyStore(flaky, backgroundScope, onReadFailure = {})
            runCurrent()
            assertEquals(1, subscriptions)
            advanceTimeBy(1_001)
            runCurrent()
            assertEquals("the first failure retries after 1 s", 2, subscriptions)

            // A success in between: the next failure is a first consecutive failure again.
            laterFailure.trySend(Unit)
            runCurrent()
            advanceTimeBy(1_001)
            runCurrent()

            assertEquals(3, subscriptions)
        }

    @Test
    fun clearAllRecordsOffForEveryKnownTool() =
        runBlocking {
            var clock = 50L
            val writes = CopyOnWriteArrayList<ToolToggle>()
            val job = SupervisorJob()
            val scope = CoroutineScope(job + Dispatchers.IO)
            val store =
                ToolPolicyStore(
                    dataStore(policyFile(), scope),
                    scope,
                    writeThrough = { writes.add(it) },
                    now = { clock },
                )
            store.setEnabled("send_sms", true)
            store.applyRemote(ToolToggle("place_call", true, 2_000L, "always"))
            writes.clear()

            clock = 1_000L
            store.clearAll(alsoTools = setOf("web_search"))

            val expected =
                mapOf(
                    "send_sms" to ToolToggle("send_sms", false, 1_000L),
                    // Never stamped at or behind the edit it replaces, so off still wins.
                    "place_call" to ToolToggle("place_call", false, 2_001L),
                    "web_search" to ToolToggle("web_search", false, 1_000L),
                )
            assertEquals(expected, store.current())
            assertEquals(expected.values.toSet(), writes.toSet())
            withTimeout(30_000) { store.enabledTools.first { it.isEmpty() } }
            assertFalse(store.isEnabled("send_sms"))
            job.cancelAndJoin()
        }

    @Test
    fun clearAllLockedRefusesToRunWithoutThePolicyLock() =
        runBlocking {
            val job = SupervisorJob()
            val scope = CoroutineScope(job + Dispatchers.IO)
            val store = ToolPolicyStore(dataStore(policyFile(), scope), scope)
            store.setEnabled("send_sms", true)

            val unlocked = runCatching { store.clearAllLocked(emptySet()) }.exceptionOrNull()
            assertTrue("expected an IllegalStateException, got $unlocked", unlocked is IllegalStateException)
            // The refused call wrote nothing.
            assertTrue(store.current().getValue("send_sms").enabled)

            val offs = store.withPolicyLock { store.clearAllLocked(emptySet()) }
            assertEquals(listOf("send_sms"), offs.map { it.tool })
            assertFalse(store.current().getValue("send_sms").enabled)
            job.cancelAndJoin()
        }

    @Test
    fun isDisabledBeforePolicyLoads() =
        runBlocking {
            val job = SupervisorJob()
            val scope = CoroutineScope(job + Dispatchers.IO)
            val store = ToolPolicyStore(dataStore(policyFile(), scope), scope)
            // Fail closed: nothing is callable until the persisted policy has loaded.
            assertFalse(store.isEnabled("send_sms"))
            job.cancelAndJoin()
        }

    private companion object {
        const val STRESS_WORKERS = 24
        const val STRESS_STORES = 10
        const val STRESS_WAIT_MILLIS = 5_000L
    }
}
