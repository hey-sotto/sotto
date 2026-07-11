// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import rikka.shizuku.Shizuku

/**
 * Runs a shell command through the Shizuku service, so it executes as the ADB `shell` user
 * (uid 2000) rather than the app's unprivileged uid (docs/specs/tools.md section 6.2). The
 * elevated tools proxy their privileged calls through this.
 *
 * `Shizuku.newProcess` is a restricted API, so it is reached by reflection, the documented way
 * for a client to spawn a privileged process.
 */
object ShizukuShell {
    /** The outcome of one elevated command: its exit code and its captured output. */
    data class Result(val exitCode: Int, val stdout: String, val stderr: String)

    /** Run [command] via `sh -c` as the Shizuku shell user and capture its output. */
    suspend fun run(command: String): Result =
        withContext(Dispatchers.IO) {
            val newProcess =
                Shizuku::class.java.getDeclaredMethod(
                    "newProcess",
                    Array<String>::class.java,
                    Array<String>::class.java,
                    String::class.java,
                )
            newProcess.isAccessible = true
            val process =
                newProcess.invoke(null, arrayOf("sh", "-c", command), null, null) as Process
            val stdout = process.inputStream.bufferedReader().use { it.readText() }
            val stderr = process.errorStream.bufferedReader().use { it.readText() }
            val exit = process.waitFor()
            Result(exit, stdout.trim(), stderr.trim())
        }
}

/**
 * The device executor for Shizuku-backed elevated tools (docs/specs/tools.md section 6). It is
 * invoked only after [ToolInvocationHandler] has cleared the policy and capability checks and
 * routed the call through the [ElevatedActionGate], so a running instance means the grant is
 * held; here it performs the privileged effect through [ShizukuShell].
 *
 * v1 implements `toggle_setting` (write a `system`/`secure`/`global` setting, the ADB-level
 * capability); `app_control` and `set_location_mode` land as their own effects.
 */
class ShizukuElevatedExecutor : DeviceToolExecutor {
    override suspend fun execute(
        tool: String,
        arguments: JsonElement,
    ): ToolOutcome =
        when (tool) {
            "toggle_setting" -> toggleSetting(arguments)
            else -> ToolOutcome.Unavailable("unsupported_tool")
        }

    private suspend fun toggleSetting(arguments: JsonElement): ToolOutcome {
        val obj = arguments as? JsonObject
        val namespace = obj?.get("namespace")?.jsonPrimitive?.content ?: "system"
        val key = obj?.get("key")?.jsonPrimitive?.content
        val value = obj?.get("value")?.jsonPrimitive?.content
        // One decision point: each branch names its own failure, and the else branch smart-casts
        // key and value to non-null, so the write runs only on fully validated arguments.
        return when {
            obj == null -> ToolOutcome.Failed("bad_arguments", "expected an object")
            key == null -> ToolOutcome.Failed("bad_arguments", "missing 'key'")
            value == null -> ToolOutcome.Failed("bad_arguments", "missing 'value'")
            namespace !in ALLOWED_NAMESPACES ->
                ToolOutcome.Failed("bad_arguments", "namespace must be system, secure, or global")
            else -> writeSetting(namespace, key, value)
        }
    }

    private suspend fun writeSetting(
        namespace: String,
        key: String,
        value: String,
    ): ToolOutcome {
        val write = ShizukuShell.run("settings put $namespace $key $value")
        if (write.exitCode != 0) {
            return ToolOutcome.Failed("settings_put_failed", write.stderr.ifBlank { "exit ${write.exitCode}" })
        }
        val readBack = ShizukuShell.run("settings get $namespace $key")
        return ToolOutcome.Ok(
            buildJsonObject {
                put("namespace", namespace)
                put("key", key)
                put("value", readBack.stdout)
            },
        )
    }

    private companion object {
        val ALLOWED_NAMESPACES = setOf("system", "secure", "global")
    }
}
