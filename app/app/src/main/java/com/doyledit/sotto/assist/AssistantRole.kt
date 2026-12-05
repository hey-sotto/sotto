// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.assist

import android.app.role.RoleManager
import android.content.Context
import android.content.Intent
import android.os.Build
import android.provider.Settings
import androidx.annotation.RequiresApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/** Where this phone's assistant role stands for Sotto. */
enum class AssistantRoleStatus {
    /** This device has no assistant role to hold (it exposes neither the role nor the setting). */
    UNSUPPORTED,

    /** The role exists and some other app (or none) holds it; Sotto may ask for it. */
    AVAILABLE,

    /** Sotto is this phone's assistant, so the assist gesture reaches it. */
    HELD,
}

/** Reads the phone's current assistant role. The device implementation, or a fake in tests. */
fun interface AssistantRoleSource {
    /** Where the role stands right now. */
    fun status(): AssistantRoleStatus
}

/**
 * The app's view of the Android assistant role (issue #289, part of the voice-invocation epic
 * #282), which is what makes an assist gesture reach Sotto at all and what lets a spoken reply
 * route as assistant audio ([com.doyledit.sotto.voice.speechAudioUsage]).
 *
 * The role is granted outside the app: the user leaves for the role dialog (or the voice-input
 * settings screen on pre-Q phones) and comes back, and Android tells no one when it moves. So
 * the status is re-read on demand ([refresh]) rather than observed, and held in a
 * [StateFlow] so a screen showing it recomposes when it changes.
 *
 * Arguments:
 *     source: Where the role status is read from.
 */
class AssistantRoleController(
    private val source: AssistantRoleSource,
) {
    private val _status = MutableStateFlow(source.status())

    /** The last read status. */
    val status: StateFlow<AssistantRoleStatus> = _status.asStateFlow()

    /** Whether Sotto is the phone's assistant right now. */
    val holdsRole: Boolean get() = _status.value == AssistantRoleStatus.HELD

    /** Whether there is a role to ask for: it exists on this device and Sotto does not hold it. */
    val canRequest: Boolean get() = _status.value == AssistantRoleStatus.AVAILABLE

    /** Re-read the role (on resume, or after the role dialog returns) and return the answer. */
    fun refresh(): AssistantRoleStatus = source.status().also { _status.value = it }

    /** Re-read the role and say whether Sotto holds it. */
    fun refreshHeld(): Boolean = refresh() == AssistantRoleStatus.HELD

    companion object {
        /**
         * Build the on-device controller, reading the role through [RoleManager] on Android 10+
         * and through the legacy `assistant` secure setting below it.
         *
         * Arguments:
         *     context: Any context; the application context is retained.
         */
        fun forContext(context: Context): AssistantRoleController =
            AssistantRoleController(AssistantRoleSettings.source(context.applicationContext))
    }
}

/**
 * The device-side reading and requesting of the assistant role, split across the two eras of the
 * platform API:
 *
 *  - **Android 10+** exposes it as [RoleManager.ROLE_ASSISTANT]: the app can ask whether the role
 *    exists, whether it holds it, and can launch the system's role-request dialog.
 *  - **Android 8 and 9** (the app's `minSdk` is 26) have no role API. The assistant is the
 *    `assistant` secure setting, readable but not writable by an app, so the request leg opens
 *    the voice-input settings screen and the user picks Sotto there.
 *
 * The setting parsing is pure and unit-tested: the value is a flattened component
 * (`package/class`) or a bare package, and a prefix compare would let a lookalike package
 * ("com.doyledit.sotto.clone") read as this app.
 */
object AssistantRoleSettings {
    /** The secure setting naming the phone's assistant on pre-Q Android. */
    const val ASSISTANT_SETTING = "assistant"

    /**
     * Whether [setting], the `assistant` secure setting's value, names [packageName].
     *
     * Arguments:
     *     setting: The setting value: a flattened `package/class` component, a bare package,
     *         null (no assistant set), or empty.
     *     packageName: The package to test for.
     */
    fun holdsAssistant(
        setting: String?,
        packageName: String,
    ): Boolean {
        if (setting.isNullOrBlank()) return false
        return setting.substringBefore('/') == packageName
    }

    /**
     * The live role source for [context]: the role manager where it exists, the secure setting
     * below it.
     *
     * Arguments:
     *     context: The context whose package and content resolver are read.
     */
    fun source(context: Context): AssistantRoleSource =
        AssistantRoleSource {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                roleManagerStatus(context)
            } else {
                legacyStatus(context)
            }
        }

    /**
     * The intent that takes the user to where the assistant is chosen.
     *
     * There is deliberately no in-app grant dialog. `ROLE_ASSISTANT` is declared non-requestable
     * in AOSP's role definitions, so [RoleManager.createRequestRoleIntent] opens an activity that
     * finishes immediately with no visible dialog and no grant. The assistant picker in system
     * settings is the only real route, on every version the app supports, which is why the role
     * is read through [RoleManager] but asked for through `ACTION_VOICE_INPUT_SETTINGS`.
     */
    fun requestIntent(): Intent = Intent(Settings.ACTION_VOICE_INPUT_SETTINGS)

    @RequiresApi(Build.VERSION_CODES.Q)
    private fun roleManagerStatus(context: Context): AssistantRoleStatus {
        val roles = assistantRoles(context) ?: return AssistantRoleStatus.UNSUPPORTED
        return if (roles.isRoleHeld(RoleManager.ROLE_ASSISTANT)) {
            AssistantRoleStatus.HELD
        } else {
            AssistantRoleStatus.AVAILABLE
        }
    }

    /** The role manager, but only on a device that actually offers the assistant role. */
    @RequiresApi(Build.VERSION_CODES.Q)
    private fun assistantRoles(context: Context): RoleManager? =
        context
            .getSystemService(RoleManager::class.java)
            ?.takeIf { it.isRoleAvailable(RoleManager.ROLE_ASSISTANT) }

    private fun legacyStatus(context: Context): AssistantRoleStatus {
        val setting = Settings.Secure.getString(context.contentResolver, ASSISTANT_SETTING)
        return if (holdsAssistant(setting, context.packageName)) {
            AssistantRoleStatus.HELD
        } else {
            AssistantRoleStatus.AVAILABLE
        }
    }
}
