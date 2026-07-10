// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.tools

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.doyledit.sotto.tools.ElevatedActionDecision
import com.doyledit.sotto.tools.ElevatedActionGate
import com.doyledit.sotto.tools.InMemoryElevatedActionAuditLog
import com.doyledit.sotto.tools.RealShizukuBridge
import com.doyledit.sotto.tools.ShizukuElevatedExecutor
import com.doyledit.sotto.tools.ShizukuGrantManager
import com.doyledit.sotto.tools.ShizukuGrantState
import com.doyledit.sotto.tools.ShizukuShell
import com.doyledit.sotto.tools.ToolOutcome
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/**
 * Drives the Shizuku (elevated) card on the tools screen: the live grant state, the explicit
 * grant request, and a self-test that runs one real elevated action through the same
 * [ElevatedActionGate] the tool loop uses (docs/specs/tools.md section 6.2). It is the
 * on-device proof that the Shizuku bridge, grant, gate, and executor work end to end.
 */
class ToolsViewModel : ViewModel() {
    private val bridge = RealShizukuBridge.getInstance()
    private val grantManager = ShizukuGrantManager(bridge, viewModelScope)
    private val auditLog = InMemoryElevatedActionAuditLog()
    private val gate = ElevatedActionGate(auditLog)
    private val executor = ShizukuElevatedExecutor()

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
