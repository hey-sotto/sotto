// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [IntentToolExecutor] (docs/specs/tools.md section 6, `open_app`,
 * `start_navigation`, `share_content`). They drive the executor against a fake [AppIntents]
 * seam, covering each tool's happy path, a missing argument, the `open_app` no-match
 * `unavailable` mapping, and an unsupported tool `name`.
 */
class IntentToolExecutorTest {
    private class FakeIntents(var appResolves: Boolean = true) : AppIntents {
        val opened = mutableListOf<String>()
        val navigated = mutableListOf<String>()
        val shared = mutableListOf<String>()

        override fun openApp(app: String): Boolean {
            opened.add(app)
            return appResolves
        }

        override fun navigate(destination: String) {
            navigated.add(destination)
        }

        override fun share(content: String) {
            shared.add(content)
        }
    }

    @Test
    fun openAppLaunchesResolvedApp() =
        runBlocking {
            val intents = FakeIntents(appResolves = true)
            val outcome = IntentToolExecutor(intents).execute("open_app", buildJsonObject { put("app", "Maps") })

            assertTrue(outcome is ToolOutcome.Ok)
            assertEquals(listOf("Maps"), intents.opened)
        }

    @Test
    fun openAppWithNoMatchIsFailedNotUnavailable() =
        runBlocking {
            // A missing target app is a retryable Failed, not Unavailable: the open_app capability
            // itself is present, so the tool must stay callable for a corrected retry this turn.
            val intents = FakeIntents(appResolves = false)
            val outcome = IntentToolExecutor(intents).execute("open_app", buildJsonObject { put("app", "Nope") })

            assertEquals("app_not_found", (outcome as ToolOutcome.Failed).code)
        }

    @Test
    fun openAppWithoutNameIsBadArguments() =
        runBlocking {
            val outcome = IntentToolExecutor(FakeIntents()).execute("open_app", buildJsonObject { })

            assertEquals("bad_arguments", (outcome as ToolOutcome.Failed).code)
        }

    @Test
    fun navigateStartsNavigation() =
        runBlocking {
            val intents = FakeIntents()
            val outcome =
                IntentToolExecutor(intents).execute("start_navigation", buildJsonObject { put("destination", "SFO") })

            assertTrue(outcome is ToolOutcome.Ok)
            assertEquals(listOf("SFO"), intents.navigated)
        }

    @Test
    fun shareSharesContent() =
        runBlocking {
            val intents = FakeIntents()
            val args = buildJsonObject { put("content", "https://x.dev") }
            val outcome = IntentToolExecutor(intents).execute("share_content", args)

            assertTrue(outcome is ToolOutcome.Ok)
            assertEquals(listOf("https://x.dev"), intents.shared)
        }

    @Test
    fun unsupportedToolIsFailed() =
        runBlocking {
            val outcome = IntentToolExecutor(FakeIntents()).execute("place_call", buildJsonObject { })

            assertEquals("unsupported_tool", (outcome as ToolOutcome.Failed).code)
        }
}
