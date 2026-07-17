// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.tools

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.doyledit.sotto.tools.CapabilityProbe
import com.doyledit.sotto.tools.ElevatedActionDecision
import com.doyledit.sotto.tools.ElevatedActionGate
import com.doyledit.sotto.tools.InMemoryElevatedActionAuditLog
import com.doyledit.sotto.tools.RealShizukuBridge
import com.doyledit.sotto.tools.ShizukuElevatedExecutor
import com.doyledit.sotto.tools.ShizukuGrantManager
import com.doyledit.sotto.tools.ShizukuGrantState
import com.doyledit.sotto.tools.ShizukuShell
import com.doyledit.sotto.tools.ToolLoop
import com.doyledit.sotto.tools.ToolOutcome
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/**
 * Drives the tools screen: the persisted per-tool enablement toggles (docs/specs/tools.md
 * section 4.1) and the Shizuku (elevated) card. Enablement is the DataStore-backed
 * [com.doyledit.sotto.tools.ToolPolicyStore] shared with the tool loop, so a toggle survives
 * relaunch, becomes the loop's local veto, and is written through to the Mac. The card runs
 * one real elevated action through the same [ElevatedActionGate] the loop uses (section 6.2).
 */
class ToolsViewModel(app: Application) : AndroidViewModel(app) {
    private val bridge = RealShizukuBridge.getInstance()
    private val grantManager = ShizukuGrantManager(bridge, viewModelScope)
    private val auditLog = InMemoryElevatedActionAuditLog()
    private val gate = ElevatedActionGate(auditLog)
    private val executor = ShizukuElevatedExecutor()

    // The process-wide tool loop: its policy store is the one persisted source of enablement
    // truth the screen and the loop share, and its capability probe is what the loop reports.
    private val toolLoop = ToolLoop.getInstance(app)
    private val policyStore = toolLoop.policyStore

    /** The enabled tool ids the screen renders, persisted and shared with the tool loop. */
    val enabledTools: StateFlow<Set<String>> = policyStore.enabledTools

    /**
     * Flip a tool's enablement: persist it locally and write it through to the Mac.
     *
     * Arguments:
     *     tool: The tool's canonical registry `name`.
     *     enabled: The new enablement.
     */
    fun setEnabled(
        tool: String,
        enabled: Boolean,
    ) {
        viewModelScope.launch { policyStore.setEnabled(tool, enabled) }
    }

    /**
     * The runtime permission to request when the user enables [tool], or null when the tool has
     * none to request (docs/specs/tools.md section 6). Enabling is policy and granting is
     * capability, two separate axes (section 4.3): a denied dialog still leaves the tool enabled,
     * and the Mac simply keeps it in tier two annotated `(permission needed)` (section 2.2).
     */
    fun permissionFor(tool: String): String? = CapabilityProbe.runtimePermissionFor(tool)

    /**
     * Re-probe and re-report the phone's capabilities after a permission dialog resolves.
     * Android hands that result to the UI, not to the tool loop, so the screen is the only place
     * that knows a grant may have just moved.
     */
    fun onPermissionResult() {
        toolLoop.notifyCapabilitiesChanged()
    }

    /** The live Shizuku grant state for the card. */
    val grantState: StateFlow<ShizukuGrantState> = grantManager.grantState

    private val _result = MutableStateFlow<String?>(null)

    /** The last action's human-readable outcome, or null before anything ran. */
    val result: StateFlow<String?> = _result.asStateFlow()

    private val _busy = MutableStateFlow(false)

    /** True while a grant request or the elevated test is in flight. */
    val busy: StateFlow<Boolean> = _busy.asStateFlow()

    /** How many decisions the elevated gate has recorded this session. */
    val auditCount: StateFlow<List<*>> = auditLog.entries

    /** Ask the user for the Shizuku grant (the only path to Granted). */
    fun requestGrant() {
        if (_busy.value) return
        viewModelScope.launch {
            _busy.value = true
            val state = grantManager.requestGrant()
            _result.value = "Grant request resolved: $state"
            _busy.value = false
        }
    }

    /**
     * Run one real elevated action through the gate: toggle the visible touch-feedback dev
     * setting (`show_touches`), which needs privilege a normal app lacks. A blocked decision
     * (no grant) surfaces as `unavailable`, exactly as a live tool call would.
     */
    fun runElevatedTest() {
        if (_busy.value) return
        viewModelScope.launch {
            _busy.value = true
            // Re-read the live grant before deciding, so a revoke in the Shizuku app blocks here.
            bridge.refresh()
            val invocationId = "selftest"
            when (val decision = gate.authorize("toggle_setting", invocationId, grantManager.currentState())) {
                is ElevatedActionDecision.Block -> _result.value = "Blocked (unavailable): ${decision.reason}"
                ElevatedActionDecision.Allow -> _result.value = runToggle()
            }
            _busy.value = false
        }
    }

    private suspend fun runToggle(): String {
        val uid = ShizukuShell.run("id -u").stdout
        val current = ShizukuShell.run("settings get system show_touches").stdout
        val next = if (current.trim() == "1") "0" else "1"
        val outcome =
            executor.execute(
                "toggle_setting",
                buildJsonObject {
                    put("namespace", "system")
                    put("key", "show_touches")
                    put("value", next)
                },
            )
        return when (outcome) {
            is ToolOutcome.Ok -> "Elevated OK as uid=$uid. show_touches ${current.trim()} -> $next"
            is ToolOutcome.Failed -> "Failed: ${outcome.code} (${outcome.message})"
            is ToolOutcome.Unavailable -> "Unavailable: ${outcome.code}"
        }
    }
}
