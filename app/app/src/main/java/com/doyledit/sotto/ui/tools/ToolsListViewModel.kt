// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.tools

import android.content.Context
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.doyledit.sotto.assist.AssistantRoleController
import com.doyledit.sotto.tools.Capability
import com.doyledit.sotto.tools.CapabilityProbe
import com.doyledit.sotto.tools.CatalogTool
import com.doyledit.sotto.tools.ContactsAccess
import com.doyledit.sotto.tools.ToolCatalogSource
import com.doyledit.sotto.tools.ToolLoop
import com.doyledit.sotto.tools.control.Risk
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/** The tools of one risk tier, in the Mac's registry order. */
data class ToolRiskGroup(
    val risk: Risk,
    val tools: List<CatalogTool>,
)

/**
 * What the Tools list shows.
 *
 * Arguments:
 *     loading: True while the first catalog read is in flight.
 *     tools: Every tool in the Mac's catalog (the live copy, or the cached one offline).
 *     fromCache: True when the Mac could not be reached and [tools] is its last copy.
 *     error: Why there is nothing to list, or null.
 *     granted: The capability keys the phone holds right now.
 *     blocked: Capability keys whose runtime permission was denied with no dialog left to show,
 *         so only the system settings page can grant them.
 *     assistantHeld: Whether sotto is the phone's default assistant. Texting is offered only then.
 */
data class ToolsListState(
    val loading: Boolean = true,
    val tools: List<CatalogTool> = emptyList(),
    val fromCache: Boolean = false,
    val error: String? = null,
    val granted: Set<String> = emptySet(),
    val blocked: Set<String> = emptySet(),
    val assistantHeld: Boolean = true,
) {
    /** [tools] grouped by risk, lowest tier first, skipping tiers with no tool. */
    val groups: List<ToolRiskGroup>
        get() =
            Risk.entries
                .map { risk -> ToolRiskGroup(risk, tools.filter { it.risk == risk }) }
                .filter { it.tools.isNotEmpty() }

    /**
     * What the Tools screen's Contacts card does when tapped, or null once contacts are allowed.
     * It stands apart from any tool row, so contacts can be allowed before a tool is switched on.
     */
    fun contactsAllowAction(): AllowAction? =
        when (ContactsAccess.step(granted = Capability.CONTACTS in granted, blocked = Capability.CONTACTS in blocked)) {
            ContactsAccess.Step.None -> null
            ContactsAccess.Step.OpenSettings -> AllowAction.OpenSettings
            ContactsAccess.Step.Ask ->
                AllowAction.Request(CapabilityProbe.runtimePermissionsForCapability(Capability.CONTACTS))
        }

    /** The permission line for [tool] under the current grants. */
    fun statusOf(tool: CatalogTool): String = toolStatusLabel(tool, granted)

    /** The row prompt for a grant [tool] is missing, or null (see [companionAccessNote]). */
    fun accessNoteOf(tool: CatalogTool) = companionAccessNote(tool, granted, blocked).takeUnless { needsRole(tool) }

    /** The row note explaining that [tool] needs the assistant role, or null when it does not. */
    fun assistantNoteOf(tool: CatalogTool): String? = ASSISTANT_NOTE.takeIf { needsRole(tool) }

    /** The row note for a tool the Mac withholds, or null (see [unavailableNote]). */
    fun unavailableNoteOf(tool: CatalogTool): String? = unavailableNote(tool)

    /** Whether [tool]'s switch reads on: the stored toggle, unless the Mac withholds the tool. */
    fun isOn(
        tool: CatalogTool,
        stored: Boolean,
    ): Boolean = stored && !tool.unavailable

    private fun needsRole(tool: CatalogTool) = !assistantHeld && tool.needsAssistantRole()
}

private fun ToolsListState.requestableGrants() = granted intersect CapabilityProbe.REQUESTABLE_CAPABILITIES

private const val ASSISTANT_NOTE =
    "Texting needs sotto set as your default assistant. Tap to open assistant settings."

/** Whether [this] sends texts, which Google Play allows only for the default assistant. */
internal fun CatalogTool.needsAssistantRole(): Boolean = runsOnPhone && capability == Capability.SMS

/** What tapping a row's "... off, tap to allow" line does. */
sealed interface AllowAction {
    /** Ask the system for [permissions]. */
    data class Request(val permissions: List<String>) : AllowAction

    /** Open the app's system settings page: the system will not show the dialog again. */
    data object OpenSettings : AllowAction
}

/**
 * Drives the Tools screen's list: the Mac's tool catalog (docs/specs/tools.md section 4.5), the
 * persisted toggles shared with the tool loop, and each tool's permission state. The catalog is
 * read when the screen opens and again on [refresh]; offline, the last copy the Mac sent is
 * listed instead, so a tool can still be toggled (the toggle syncs when the Mac is back).
 *
 * Arguments:
 *     source: The catalog read and its cached copy.
 *     enabledTools: The enabled tool ids, from the shared policy store.
 *     persist: Stores a toggle edit, which also writes it through to the Mac.
 *     grantedCapabilities: The capability keys the phone holds right now, read fresh.
 *     onCapabilitiesChanged: Tells the tool loop a grant may have moved, so it re-reports.
 *     blockedStore: Remembers the permissions the system will no longer ask for, across restarts.
 *     holdsAssistantRole: Whether sotto is the default assistant right now, read fresh. The SMS
 *         tool is neither enabled nor granted while it is false.
 */
@Suppress("LongParameterList")
class ToolsListViewModel(
    private val source: ToolCatalogSource,
    val enabledTools: StateFlow<Set<String>>,
    private val persist: suspend (tool: String, enabled: Boolean) -> Unit,
    private val grantedCapabilities: () -> Set<String>,
    private val onCapabilitiesChanged: () -> Unit,
    private val blockedStore: BlockedGrantStore,
    private val holdsAssistantRole: () -> Boolean,
) : ViewModel() {
    private val mutableState =
        MutableStateFlow(
            grantedCapabilities().let { granted ->
                ToolsListState(
                    granted = granted,
                    blocked = blockedStore.load() - granted,
                    assistantHeld = holdsAssistantRole(),
                )
            },
        )

    /** The list the screen renders. */
    val state: StateFlow<ToolsListState> = mutableState.asStateFlow()

    init {
        refresh()
    }

    /** Read the catalog again, keeping what is listed until the new answer lands. */
    fun refresh() {
        viewModelScope.launch {
            mutableState.update {
                it.copy(loading = true, granted = grantedCapabilities(), assistantHeld = holdsAssistantRole())
            }
            try {
                val loaded = source.load()
                mutableState.update {
                    it.copy(loading = false, tools = loaded.tools, fromCache = loaded.fromCache, error = null)
                }
            } catch (failure: CancellationException) {
                throw failure
            } catch (
                @Suppress("TooGenericExceptionCaught") failure: Exception,
            ) {
                // Nothing live and nothing cached: say why, but keep any tools already on screen.
                mutableState.update { it.copy(loading = false, error = failure.message ?: LOAD_FAILED) }
            }
        }
    }

    /**
     * Flip a tool's enablement: persist it locally and write it through to the Mac. A tool the
     * Mac currently withholds is left alone, so its stored toggle survives until it returns.
     *
     * Arguments:
     *     tool: The tool's canonical registry `name`.
     *     enabled: The new enablement.
     */
    fun setEnabled(
        tool: String,
        enabled: Boolean,
    ) {
        if (mutableState.value.tools.any { it.name == tool && it.unavailable }) return
        viewModelScope.launch { persist(tool, enabled) }
    }

    /**
     * The runtime permissions to request when the user enables [tool], or empty when it has none
     * to request. Enabling is policy and granting is capability, two separate axes (tools.md
     * section 4.3): a denied dialog still leaves the tool enabled, and the Mac keeps it
     * annotated `(permission needed)` (section 2.2). The catalog's own `capability` key names
     * the grant, so this covers every tool the Mac lists, not a fixed set.
     */
    fun permissionsFor(tool: CatalogTool) = runtimePermissions(tool.capability.takeIf { canEnable(tool) })

    /**
     * Whether the user may switch [tool] on. Texting needs sotto to be the default assistant
     * (Google Play allows `SEND_SMS` only then), so it cannot be enabled, and its permission is
     * never requested, until that role is held.
     */
    fun canEnable(tool: CatalogTool): Boolean = !tool.needsAssistantRole() || mutableState.value.assistantHeld

    /**
     * The runtime permissions [tool] is missing (its own `CALL_PHONE`, then its companions), for
     * the row's "tap to allow". Empty once they are granted.
     */
    fun missingPermissionsFor(
        tool: CatalogTool,
        blocked: Set<String> = emptySet(),
    ): List<String> =
        missingAccessCapabilities(tool, mutableState.value.granted)
            .filter { it !in blocked }
            .mapNotNull(CapabilityProbe.CAPABILITY_PERMISSIONS::get)

    /**
     * Re-read the grants and re-report them after a permission dialog resolves. Android hands
     * that result to the UI, not to the tool loop, so the screen is the only place that knows a
     * grant may have just moved.
     */
    fun onPermissionResult(permanentlyDenied: Collection<String> = emptyList()) {
        val newlyBlocked = permanentlyDenied.mapNotNull(CapabilityProbe::capabilityForPermission)
        mutableState.update { it.withGrants(grantedCapabilities(), newlyBlocked) }
        blockedStore.save(mutableState.value.blocked)
        onCapabilitiesChanged()
    }

    /**
     * Re-read the grants when the screen comes back to the foreground, so a grant made in system
     * settings (notification access, say) updates its row. The tool loop already hears of those
     * through its own signals, but a runtime permission granted in settings tells no one, so a
     * changed grant of a requestable capability (the Mac's tool gate hangs on it) is re-reported here.
     */
    fun onResume() {
        val before = mutableState.value.requestableGrants()
        mutableState.update { it.withGrants(grantedCapabilities()).copy(assistantHeld = holdsAssistantRole()) }
        blockedStore.save(mutableState.value.blocked)
        if (mutableState.value.requestableGrants() != before) onCapabilitiesChanged()
    }

    /**
     * What tapping [tool]'s "... off, tap to allow" line should do, or null when it has no such line.
     * The settings page when the system has stopped asking, otherwise the request itself.
     */
    fun allowActionFor(tool: CatalogTool): AllowAction? {
        val state = mutableState.value
        val target = accessTarget(tool, state.granted, state.blocked)
        return when {
            !canEnable(tool) || target == null -> null
            target.blocked -> AllowAction.OpenSettings
            // Ask only for what the system will still show; a blocked companion would answer at once.
            else -> AllowAction.Request(missingPermissionsFor(tool, state.blocked))
        }
    }

    // Fresh grants, with a key dropped from [ToolsListState.blocked] once it is granted.
    private fun ToolsListState.withGrants(
        granted: Set<String>,
        newlyBlocked: Collection<String> = emptyList(),
    ) = copy(granted = granted, blocked = (blocked + newlyBlocked) - granted)

    private fun runtimePermissions(capability: String?) = CapabilityProbe.runtimePermissionsForCapability(capability)

    companion object {
        private const val LOAD_FAILED = "Could not load the tool list from your Mac."

        /** A factory over the process-wide tool-loop graph (its policy store and catalog). */
        fun factory(context: Context): ViewModelProvider.Factory =
            viewModelFactory {
                initializer {
                    val toolLoop = ToolLoop.getInstance(context.applicationContext)
                    ToolsListViewModel(
                        source = toolLoop.catalogSource,
                        enabledTools = toolLoop.policyStore.enabledTools,
                        persist = toolLoop.policyStore::setEnabled,
                        grantedCapabilities = toolLoop::grantedCapabilities,
                        onCapabilitiesChanged = toolLoop::notifyCapabilitiesChanged,
                        blockedStore = BlockedGrantStore.forContext(context.applicationContext),
                        holdsAssistantRole = { AssistantRoleController.forContext(context).holdsRole },
                    )
                }
            }
    }
}
