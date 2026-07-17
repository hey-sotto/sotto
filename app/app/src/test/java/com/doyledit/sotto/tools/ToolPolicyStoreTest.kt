// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.util.concurrent.CopyOnWriteArrayList

/**
 * The DataStore-backed tool policy mirror (docs/specs/tools.md section 4.1): its edits
 * survive a relaunch, its synchronous veto reflects the persisted set, and every edit is
 * written through to the Mac authority. Runs against a real Preferences DataStore over a
 * temp file (no Android runtime needed) on real dispatchers, mirroring the app's other
 * `runBlocking` transport tests.
 */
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
            withTimeout(5_000) { store2.enabledTools.first { "send_sms" in it } }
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
            withTimeout(5_000) { store.enabledTools.first { "set_timer" in it } }
            store.setEnabled("set_timer", false)
            withTimeout(5_000) { store.enabledTools.first { "set_timer" !in it } }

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
                    writeThrough = { tool, enabled -> writes.add(tool to enabled) },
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
                    writeThrough = { _, _ -> error("the link is down") },
                )

            // A write-through failure must not lose the optimistic local edit.
            store.setEnabled("calendar_read", true)
            withTimeout(5_000) { store.enabledTools.first { "calendar_read" in it } }
            assertTrue(store.isEnabled("calendar_read"))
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
}
