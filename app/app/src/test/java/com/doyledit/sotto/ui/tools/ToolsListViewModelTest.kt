// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.tools

import com.doyledit.sotto.settings.FakePreferenceBackend
import com.doyledit.sotto.tools.CatalogTool
import com.doyledit.sotto.tools.InMemoryToolCatalogCache
import com.doyledit.sotto.tools.PlaceCallToolExecutor
import com.doyledit.sotto.tools.RecipientResolver
import com.doyledit.sotto.tools.SmsToolExecutor
import com.doyledit.sotto.tools.ToolCatalogClient
import com.doyledit.sotto.tools.ToolCatalogSource
import com.doyledit.sotto.tools.control.Risk
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * The Tools screen's list is the Mac's catalog (docs/specs/tools.md section 4.5), not a
 * hardcoded set: every catalog tool is listed, grouped by risk, toggleable, and still listed
 * from the cached copy when the Mac is out of reach. `test:ci`: fakes for the Mac and the store.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ToolsListViewModelTest {
    @Before
    fun setUp() {
        Dispatchers.setMain(UnconfinedTestDispatcher())
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    private val sms = CatalogTool("send_sms", "Send SMS", "Text someone.", Risk.HIGH, "phone", "sms")
    private val battery =
        CatalogTool("get_battery", "Battery status", "Charge level.", Risk.LOW, "phone", "device_status")
    private val clipboard =
        CatalogTool("read_clipboard", "Read clipboard", "What you copied.", Risk.MEDIUM, "phone", "clipboard_read")
    private val webSearch = CatalogTool("web_search", "Search the web", "Look it up.", Risk.LOW, "mac", null)
    private val everything = listOf(sms, battery, clipboard, webSearch)

    private class FakeClient(var tools: List<CatalogTool>?) : ToolCatalogClient {
        override suspend fun catalog(): List<CatalogTool> = tools ?: error("the Mac is unreachable")
    }

    private val enabled = MutableStateFlow<Set<String>>(emptySet())
    private val persisted = mutableListOf<Pair<String, Boolean>>()
    private var granted = emptySet<String>()
    private var capabilityPokes = 0
    private var assistantHeld = true

    private fun viewModel(
        client: ToolCatalogClient,
        cache: InMemoryToolCatalogCache = InMemoryToolCatalogCache(),
        blockedStore: BlockedGrantStore = BlockedGrantStore(FakePreferenceBackend()),
    ) = ToolsListViewModel(
        source = ToolCatalogSource(client, cache),
        enabledTools = enabled,
        persist = { tool, on -> persisted += tool to on },
        grantedCapabilities = { granted },
        onCapabilitiesChanged = { capabilityPokes += 1 },
        blockedStore = blockedStore,
        holdsAssistantRole = { assistantHeld },
    )

    @Test
    fun settingAnUnavailableToolIsANoOp() =
        runTest {
            val gone = webSearch.copy(unavailableReason = "no_search_backend")
            val vm = viewModel(FakeClient(listOf(gone, battery)))

            vm.setEnabled("web_search", true)
            vm.setEnabled("get_battery", true)

            assertEquals(listOf("get_battery" to true), persisted)
        }

    @Test
    fun rendersEveryCatalogTool() =
        runTest {
            val vm = viewModel(FakeClient(everything))

            val state = vm.state.value

            assertEquals(everything.map { it.name }, state.tools.map { it.name })
            assertFalse(state.loading)
            assertFalse(state.fromCache)
            assertNull(state.error)
            // Grouped by risk, lowest tier first, each tool in exactly one group.
            assertEquals(listOf(Risk.LOW, Risk.MEDIUM, Risk.HIGH), state.groups.map { it.risk })
            assertEquals(listOf("get_battery", "web_search"), state.groups[0].tools.map { it.name })
            assertEquals(listOf("read_clipboard"), state.groups[1].tools.map { it.name })
            assertEquals(listOf("send_sms"), state.groups[2].tools.map { it.name })
        }

    @Test
    fun fallsBackToCachedCatalogOffline() =
        runTest {
            val vm = viewModel(FakeClient(null), InMemoryToolCatalogCache(everything))

            val state = vm.state.value

            assertEquals(everything.map { it.name }, state.tools.map { it.name })
            assertTrue(state.fromCache)
            assertNull(state.error)
        }

    @Test
    fun aSuccessfulReadRefreshesTheCacheForTheNextOfflineStart() =
        runTest {
            val cache = InMemoryToolCatalogCache()
            viewModel(FakeClient(everything), cache)

            val offline = viewModel(FakeClient(null), cache)

            assertEquals(everything.map { it.name }, offline.state.value.tools.map { it.name })
            assertTrue(offline.state.value.fromCache)
        }

    @Test
    fun noCatalogAndNoCacheSaysSoAndRetryRecovers() =
        runTest {
            val client = FakeClient(null)
            val vm = viewModel(client)

            assertTrue(vm.state.value.tools.isEmpty())
            assertEquals("the Mac is unreachable", vm.state.value.error)
            assertFalse(vm.state.value.loading)

            client.tools = everything
            vm.refresh()

            assertEquals(everything.size, vm.state.value.tools.size)
            assertNull(vm.state.value.error)
        }

    @Test
    fun webSearchIsToggleable() =
        runTest {
            val vm = viewModel(FakeClient(everything))

            vm.setEnabled("web_search", true)

            assertEquals(listOf("web_search" to true), persisted)
            // A Mac-side tool has no OS grant to ask for.
            assertEquals(emptyList<String>(), vm.permissionsFor(webSearch))
        }

    @Test
    fun enablingAPhoneToolWithARuntimePermissionAsksForIt() =
        runTest {
            val vm = viewModel(FakeClient(everything))

            assertEquals(SmsToolExecutor.SEND_SMS_PERMISSION, vm.permissionsFor(sms).first())
            // Ungated and special-access capabilities have no runtime permission to request.
            assertEquals(emptyList<String>(), vm.permissionsFor(battery))
        }

    @Test
    fun smsIsOfferedOnlyWhileSottoIsTheAssistant() =
        runTest {
            assistantHeld = false
            val vm = viewModel(FakeClient(everything))

            assertFalse(vm.canEnable(sms))
            assertEquals(emptyList<String>(), vm.permissionsFor(sms))
            assertNull(vm.allowActionFor(sms))
            assertNotNull(vm.state.value.assistantNoteOf(sms))
            // Tools that do not text are untouched.
            assertTrue(vm.canEnable(battery))
            assertNull(vm.state.value.assistantNoteOf(battery))

            assistantHeld = true
            vm.onResume()

            assertTrue(vm.canEnable(sms))
            assertEquals(SmsToolExecutor.SEND_SMS_PERMISSION, vm.permissionsFor(sms).first())
            assertNull(vm.state.value.assistantNoteOf(sms))
        }

    @Test
    fun aLostAssistantRoleHidesTheContactsNoteOfAnEnabledSmsTool() =
        runTest {
            val vm = viewModel(FakeClient(everything))
            enabled.value = setOf("send_sms")
            granted = setOf("sms")
            vm.onResume()
            // Role held, contacts missing: the note is offered.
            assertNotNull(vm.state.value.accessNoteOf(sms))

            assistantHeld = false
            vm.onResume()

            assertNull("a tap on it would do nothing", vm.state.value.accessNoteOf(sms))
            assertNotNull(vm.state.value.assistantNoteOf(sms))
        }

    @Test
    fun enablingContactsToolRequestsReadContacts() =
        runTest {
            val vm = viewModel(FakeClient(everything))

            // "text Mom" and "call Mom" need the address book, so enabling either asks for it.
            assertTrue(RecipientResolver.READ_CONTACTS_PERMISSION in vm.permissionsFor(sms))
            val call = CatalogTool("place_call", "Place a call", "Call someone.", Risk.HIGH, "phone", "phone_call")
            assertTrue(RecipientResolver.READ_CONTACTS_PERMISSION in vm.permissionsFor(call))
            assertFalse(RecipientResolver.READ_CONTACTS_PERMISSION in vm.permissionsFor(battery))
        }

    @Test
    fun anEnabledToolMissingContactsAccessOffersToAllowItFromItsRow() =
        runTest {
            // The owner's real state: send_sms was enabled (by sync) before this build asked for
            // contacts, so the enable-time dialog never fires. The row has to offer it.
            granted = setOf("sms")
            val vm = viewModel(FakeClient(everything))

            assertEquals("Contacts access off, tap to allow", vm.state.value.accessNoteOf(sms))
            assertEquals(listOf(RecipientResolver.READ_CONTACTS_PERMISSION), vm.missingPermissionsFor(sms))

            granted = setOf("sms", "contacts")
            vm.onPermissionResult()

            assertNull(vm.state.value.accessNoteOf(sms))
            assertEquals(emptyList<String>(), vm.missingPermissionsFor(sms))
        }

    @Test
    fun aPermanentlyDeniedGrantSendsTheRowToSettingsInsteadOfARequestThatDoesNothing() =
        runTest {
            granted = setOf("sms")
            val vm = viewModel(FakeClient(everything))
            val contacts = RecipientResolver.READ_CONTACTS_PERMISSION
            assertEquals(AllowAction.Request(listOf(contacts)), vm.allowActionFor(sms))

            // A denial the system will not show a dialog for again.
            vm.onPermissionResult(permanentlyDenied = listOf(contacts))

            assertEquals("Contacts access off, open settings to allow", vm.state.value.accessNoteOf(sms))
            assertEquals(AllowAction.OpenSettings, vm.allowActionFor(sms))

            // The owner allowed it in settings and came back.
            granted = setOf("sms", "contacts")
            vm.onResume()

            assertNull(vm.state.value.accessNoteOf(sms))
            assertNull(vm.allowActionFor(sms))
        }

    @Test
    fun theContactsCardAsksThenSendsToSettingsThenGoesQuiet() =
        runTest {
            granted = emptySet()
            val vm = viewModel(FakeClient(everything))
            val contacts = RecipientResolver.READ_CONTACTS_PERMISSION
            assertEquals(AllowAction.Request(listOf(contacts)), vm.state.value.contactsAllowAction())

            vm.onPermissionResult(permanentlyDenied = listOf(contacts))
            assertEquals(AllowAction.OpenSettings, vm.state.value.contactsAllowAction())

            granted = setOf("contacts")
            vm.onResume()
            assertNull(vm.state.value.contactsAllowAction())
        }

    @Test
    fun aPermanentDenialSurvivesARestart() =
        runTest {
            granted = setOf("sms")
            val backend = FakePreferenceBackend()
            val first = viewModel(FakeClient(everything), blockedStore = BlockedGrantStore(backend))
            first.onPermissionResult(permanentlyDenied = listOf(RecipientResolver.READ_CONTACTS_PERMISSION))

            // A new process: a new ViewModel over the same stored preference.
            val second = viewModel(FakeClient(everything), blockedStore = BlockedGrantStore(backend))

            assertEquals("Contacts access off, open settings to allow", second.state.value.accessNoteOf(sms))
            assertEquals(AllowAction.OpenSettings, second.allowActionFor(sms))
        }

    @Test
    fun aGrantMadeInSettingsClearsTheStoredDenial() =
        runTest {
            granted = setOf("sms")
            val backend = FakePreferenceBackend()
            val vm = viewModel(FakeClient(everything), blockedStore = BlockedGrantStore(backend))
            vm.onPermissionResult(permanentlyDenied = listOf(RecipientResolver.READ_CONTACTS_PERMISSION))

            granted = setOf("sms", "contacts")
            vm.onResume()
            granted = setOf("sms") // revoked again later: the dialog is available once more
            val restarted = viewModel(FakeClient(everything), blockedStore = BlockedGrantStore(backend))

            assertEquals("Contacts access off, tap to allow", restarted.state.value.accessNoteOf(sms))
        }

    @Test
    fun aDenialThatCanBeAskedAgainStaysATap() =
        runTest {
            granted = setOf("sms")
            val vm = viewModel(FakeClient(everything))

            vm.onPermissionResult(permanentlyDenied = emptyList())

            assertEquals("Contacts access off, tap to allow", vm.state.value.accessNoteOf(sms))
            assertTrue(vm.allowActionFor(sms) is AllowAction.Request)
        }

    private val call = CatalogTool("place_call", "Place a call", "Call someone.", Risk.HIGH, "phone", "phone_call")
    private val callPermission = PlaceCallToolExecutor.CALL_PHONE_PERMISSION
    private val contactsPermission = RecipientResolver.READ_CONTACTS_PERMISSION

    @Test
    fun placeCallWithCallPermissionOffOffersToAllowItFromItsRow() =
        runTest {
            granted = setOf("contacts")
            val vm = viewModel(FakeClient(everything + call))

            assertEquals("Call permission off, tap to allow", vm.state.value.accessNoteOf(call))
            assertEquals(AllowAction.Request(listOf(callPermission)), vm.allowActionFor(call))

            granted = setOf("contacts", "phone_call")
            vm.onPermissionResult()

            assertNull(vm.state.value.accessNoteOf(call))
            assertNull(vm.allowActionFor(call))
        }

    @Test
    fun placeCallWithTheSystemNoLongerAskingSendsTheRowToSettings() =
        runTest {
            granted = setOf("contacts")
            val vm = viewModel(FakeClient(everything + call))

            vm.onPermissionResult(permanentlyDenied = listOf(callPermission))

            assertEquals("Call permission off, open settings to allow", vm.state.value.accessNoteOf(call))
            assertEquals(AllowAction.OpenSettings, vm.allowActionFor(call))
        }

    @Test
    fun placeCallMissingBothAsksForBothAndNamesTheCallPermission() =
        runTest {
            granted = emptySet()
            val vm = viewModel(FakeClient(everything + call))

            assertEquals("Call permission off, tap to allow", vm.state.value.accessNoteOf(call))
            assertEquals(
                AllowAction.Request(listOf(callPermission, contactsPermission)),
                vm.allowActionFor(call),
            )
        }

    @Test
    fun placeCallWithAskableCallAndBlockedContactsStillSaysTapToAllowTheCall() =
        runTest {
            granted = emptySet()
            val vm = viewModel(FakeClient(everything + call))

            vm.onPermissionResult(permanentlyDenied = listOf(contactsPermission))

            assertEquals("Call permission off, tap to allow", vm.state.value.accessNoteOf(call))
            assertEquals(AllowAction.Request(listOf(callPermission)), vm.allowActionFor(call))
        }

    @Test
    fun placeCallWithBlockedCallAndAskableContactsPointsAtTheContactsDialog() =
        runTest {
            granted = emptySet()
            val vm = viewModel(FakeClient(everything + call))

            vm.onPermissionResult(permanentlyDenied = listOf(callPermission))

            assertEquals("Contacts access off, tap to allow", vm.state.value.accessNoteOf(call))
            assertEquals(AllowAction.Request(listOf(contactsPermission)), vm.allowActionFor(call))
        }

    @Test
    fun placeCallWithBothBlockedSendsTheRowToSettingsNamingTheCallPermission() =
        runTest {
            granted = emptySet()
            val vm = viewModel(FakeClient(everything + call))

            vm.onPermissionResult(permanentlyDenied = listOf(callPermission, contactsPermission))

            assertEquals("Call permission off, open settings to allow", vm.state.value.accessNoteOf(call))
            assertEquals(AllowAction.OpenSettings, vm.allowActionFor(call))
        }

    @Test
    fun aGrantMadeInSettingsIsReReportedWhenTheScreenComesBack() =
        runTest {
            granted = setOf("contacts")
            val vm = viewModel(FakeClient(everything + call))
            val before = capabilityPokes

            vm.onResume()
            assertEquals("nothing moved, nothing to re-report", before, capabilityPokes)

            granted = setOf("contacts", "phone_call")
            vm.onResume()

            assertEquals(before + 1, capabilityPokes)
        }

    @Test
    fun otherToolsGetNoNoteForTheirOwnPermission() =
        runTest {
            granted = setOf("contacts")
            val cal = CatalogTool("calendar_read", "Read calendar", "Events.", Risk.LOW, "phone", "calendar_read")
            val vm = viewModel(FakeClient(everything + cal))

            assertNull(vm.state.value.accessNoteOf(cal))
            assertNull(vm.allowActionFor(cal))
        }

    @Test
    fun aToolWithNoCompanionAccessHasNoRowPrompt() =
        runTest {
            granted = setOf("device_status")
            val vm = viewModel(FakeClient(everything))

            assertNull(vm.state.value.accessNoteOf(battery))
            assertNull(vm.state.value.accessNoteOf(webSearch))
            assertEquals(emptyList<String>(), vm.missingPermissionsFor(battery))
        }

    @Test
    fun aPermissionResultReReadsGrantsAndTellsTheToolLoop() =
        runTest {
            val vm = viewModel(FakeClient(everything))
            assertEquals("Permission needed", vm.state.value.statusOf(sms))

            granted = setOf("sms")
            vm.onPermissionResult()

            assertEquals("Permission granted", vm.state.value.statusOf(sms))
            assertEquals(1, capabilityPokes)
        }

    @Test
    fun everyToolShowsItsPermissionState() =
        runTest {
            granted = setOf("device_status")
            val vm = viewModel(FakeClient(everything))
            val state = vm.state.value

            assertEquals("Runs on your Mac", state.statusOf(webSearch))
            assertEquals("No permission needed", state.statusOf(battery))
            assertEquals("Permission needed", state.statusOf(clipboard.copy(capability = "calendar_read")))
            assertEquals(
                "Needs notification access",
                state.statusOf(sms.copy(capability = "notifications")),
            )
            assertEquals("Needs Shizuku", state.statusOf(sms.copy(capability = "shizuku")))
            assertNotNull(state.groups)
        }

    @Test
    fun aFailedRefreshWithNoCacheKeepsTheToolsAndSurfacesTheError() =
        runTest {
            val client = FakeClient(everything)
            // A cache that never keeps anything, so the failed refresh has nothing to fall back to.
            val vm = viewModel(client, InMemoryToolCatalogCache(discardWrites = true))
            assertEquals(everything.size, vm.state.value.tools.size)

            client.tools = null
            vm.refresh()

            assertEquals(everything.size, vm.state.value.tools.size)
            assertEquals("the Mac is unreachable", vm.state.value.error)
            assertEquals(
                "Could not refresh the list: the Mac is unreachable",
                catalogNotice(vm.state.value),
            )
        }

    @Test
    fun resumingReReadsGrantsWithoutReFetchingOrPokingTheToolLoop() =
        runTest {
            val vm = viewModel(FakeClient(everything))
            assertEquals("Permission needed", vm.state.value.statusOf(sms))

            // The user granted it in system settings and came back.
            granted = setOf("sms")
            vm.onResume()

            assertEquals("Permission granted", vm.state.value.statusOf(sms))
            assertEquals(0, capabilityPokes)
        }
}
