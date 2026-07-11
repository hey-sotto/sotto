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
 * Unit tests for [DeviceToolExecutorRegistry]: an unregistered tool resolves to `unavailable`
 * with the [DeviceToolExecutorRegistry.NO_EXECUTOR] code (docs/specs/tools.md section 3.6),
 * and a registered tool is delegated to. The empty-registry case is the phone's current
 * default until the sibling issues register real executors.
 */
class DeviceToolExecutorRegistryTest {
    @Test
    fun unregisteredToolResolvesToUnavailable() =
        runBlocking {
            val registry = DeviceToolExecutorRegistry()

            val outcome = registry.execute("set_timer", buildJsonObject { })

            assertTrue(outcome is ToolOutcome.Unavailable)
            assertEquals(DeviceToolExecutorRegistry.NO_EXECUTOR, (outcome as ToolOutcome.Unavailable).code)
        }

    @Test
    fun registeredToolIsDelegatedTo() =
        runBlocking {
            val ran = ToolOutcome.Ok(buildJsonObject { put("ran", true) })
            val registry =
                DeviceToolExecutorRegistry(
                    mapOf("set_timer" to DeviceToolExecutor { _, _ -> ran }),
                )

            assertEquals(ran, registry.execute("set_timer", buildJsonObject { }))
        }
}
