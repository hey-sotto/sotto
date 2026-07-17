// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.BatteryManager
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/** A read of the battery gauge at one moment (docs/specs/tools.md section 6, `get_battery`). */
data class BatterySnapshot(val levelPercent: Int, val charging: Boolean)

/**
 * Reads the current battery level and charging state (docs/specs/tools.md section 6,
 * `get_battery`). The on-device implementation reads [BatteryManager] and the sticky battery
 * broadcast; unit tests supply a fake so the executor's mapping runs without a device. It needs
 * no runtime permission.
 */
fun interface BatteryStatus {
    /** The battery level and charging state right now. */
    fun read(): BatterySnapshot
}

/**
 * The on-device executor for `get_battery` (docs/specs/tools.md section 6). It takes no
 * arguments and reports [ToolOutcome.Ok] with the level and charging state, or
 * [ToolOutcome.Failed] if the read throws.
 *
 * Arguments:
 *     battery: The battery-gauge seam.
 */
class BatteryToolExecutor(private val battery: BatteryStatus) : DeviceToolExecutor {
    override suspend fun execute(
        tool: String,
        arguments: JsonElement,
    ): ToolOutcome =
        runCatching {
            val snapshot = battery.read()
            ToolOutcome.Ok(
                buildJsonObject {
                    put("level_percent", snapshot.levelPercent)
                    put("charging", snapshot.charging)
                },
            )
        }.getOrElse { failure ->
            if (failure is CancellationException || failure !is Exception) throw failure
            ToolOutcome.Failed("battery_read_failed", failure.message ?: "The battery status could not be read.")
        }

    companion object {
        /**
         * Build the production executor from a [context], reading the platform battery gauge.
         * Registered under `get_battery` in the tool-loop graph.
         *
         * Arguments:
         *     context: Any context; the application context is used.
         */
        fun fromContext(context: Context): BatteryToolExecutor {
            return BatteryToolExecutor(PlatformBatteryStatus(context.applicationContext))
        }
    }
}

/**
 * The on-device [BatteryStatus] over [BatteryManager] and the sticky `ACTION_BATTERY_CHANGED`
 * broadcast. Not unit-tested (it needs a real device); the executor's logic is tested through
 * the fake seam.
 */
private class PlatformBatteryStatus(private val context: Context) : BatteryStatus {
    override fun read(): BatterySnapshot {
        val manager = context.getSystemService(BatteryManager::class.java)
        val level = manager?.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY) ?: -1
        val status = context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val plugged = status?.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) ?: 0
        return BatterySnapshot(levelPercent = level, charging = plugged != 0)
    }
}
