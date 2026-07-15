// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import android.content.Context
import android.hardware.camera2.CameraManager
import com.doyledit.sotto.tools.ToolArguments.bool
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/**
 * Turns the camera flashlight on or off (docs/specs/tools.md section 6, `toggle_flashlight`).
 * The on-device implementation drives [CameraManager.setTorchMode] on the first flash-capable
 * camera; unit tests supply a fake so the executor's parsing and error mapping run without a
 * camera stack. Torch control needs no runtime permission, so there is no permission gate here.
 */
fun interface Torch {
    /**
     * Set the torch on or off.
     *
     * Arguments:
     *     on: True to turn the light on, false to turn it off.
     */
    fun setEnabled(on: Boolean)
}

/**
 * The on-device executor for `toggle_flashlight` (docs/specs/tools.md section 6). It maps the
 * `{on}` argument onto [Torch] and reports [ToolOutcome.Ok] once the torch is set,
 * [ToolOutcome.Failed] on a malformed argument, and [ToolOutcome.Unavailable] when the device
 * has no controllable flash unit (which [ToolInvocationHandler] maps to `status: unavailable`).
 *
 * Arguments:
 *     torch: The torch-control seam.
 */
class FlashlightToolExecutor(private val torch: Torch) : DeviceToolExecutor {
    override suspend fun execute(
        tool: String,
        arguments: JsonElement,
    ): ToolOutcome {
        val on =
            ToolArguments.asObject(arguments)?.bool("on")
                ?: return ToolOutcome.Failed("bad_arguments", "expected an object with boolean 'on'")
        return runCatching {
            torch.setEnabled(on)
            ToolOutcome.Ok(buildJsonObject { put("on", on) })
        }.getOrElse { failure ->
            if (failure is CancellationException || failure !is Exception) throw failure
            if (failure is NoFlashUnitException) {
                ToolOutcome.Unavailable("no_flash")
            } else {
                ToolOutcome.Failed("flashlight_failed", failure.message ?: "The flashlight could not be toggled.")
            }
        }
    }

    companion object {
        /**
         * Build the production executor from a [context], resolving a flash-capable camera once.
         * Registered under `toggle_flashlight` in the tool-loop graph.
         *
         * Arguments:
         *     context: Any context; the application context is used.
         */
        fun fromContext(context: Context): FlashlightToolExecutor {
            return FlashlightToolExecutor(CameraTorch(context.applicationContext))
        }
    }
}

/** Raised by the [Torch] seam when the device exposes no controllable flash unit. */
class NoFlashUnitException : Exception("no controllable flash unit on this device")

/**
 * The on-device [Torch] over [CameraManager.setTorchMode]. Resolves the first camera that has a
 * flash unit and toggles its torch. Not unit-tested (it needs a real camera stack); the
 * executor's logic is tested through the fake seam.
 */
private class CameraTorch(context: Context) : Torch {
    private val cameras = context.getSystemService(CameraManager::class.java)

    override fun setEnabled(on: Boolean) {
        val manager = cameras ?: throw NoFlashUnitException()
        val cameraId =
            manager.cameraIdList.firstOrNull { id ->
                manager.getCameraCharacteristics(id)
                    .get(android.hardware.camera2.CameraCharacteristics.FLASH_INFO_AVAILABLE) == true
            } ?: throw NoFlashUnitException()
        manager.setTorchMode(cameraId, on)
    }
}
