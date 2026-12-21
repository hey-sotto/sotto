// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.settings

import com.doyledit.sotto.diagnostics.FileDiagnosticsLog
import com.doyledit.sotto.diagnostics.WakeEvent
import com.doyledit.sotto.diagnostics.WakeKind
import com.doyledit.sotto.outbox.WrappedFileLocalTurnStore
import com.doyledit.sotto.storekey.AndroidStoreKeyVault
import com.doyledit.sotto.storekey.PreferenceRotationStateStore
import com.doyledit.sotto.tools.ContactHistoryStore
import com.doyledit.sotto.tools.ToolPolicyStore
import com.doyledit.sotto.ui.onboarding.OnboardingCompletionStore
import com.doyledit.sotto.ui.tools.BlockedGrantStore
import com.doyledit.sotto.voice.VoicePreferencesStore
import com.doyledit.sotto.voice.enroll.AndroidVoiceprintVault
import com.doyledit.sotto.voice.macstt.PreferenceMacTranscriptionPolicy
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.sync.Mutex
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

/**
 * The settings screen's two destructive actions (issue #299): unpair, and erase every local
 * store.
 *
 * The rules under test: unpairing revokes the peer on the sidecar rather than deleting
 * `trust.json` behind it (docs/specs/transport.md section 5.3, so the revocation persists and
 * any live connection is torn down), it drops the Mac this phone dials and nothing else, and a
 * sidecar that will not answer still leaves the user unpaired; erasing additionally empties the
 * in-memory stores that would otherwise keep serving what they already read, drops their files,
 * and clears every preference file; and neither one touches the phone's own iroh identity
 * (`node.key`) or the multi-gigabyte on-device model bundle.
 */
class LocalDataEraserTest {
    @get:Rule
    val tmp = TemporaryFolder()

    private val nodeId = "a".repeat(64)

    private lateinit var filesDir: File
    private lateinit var preferences: List<FakePreferenceBackend>
    private val revoked = mutableListOf<String>()
    private val cleared = mutableListOf<String>()

    private fun eraser(
        paired: Boolean = true,
        revoker: TrustRevoker = TrustRevoker { revoked += it },
        vaultLock: Mutex = Mutex(),
    ): LocalDataEraser {
        filesDir = tmp.newFolder("files")
        File(filesDir, "sidecar").mkdirs()
        File(filesDir, "models").mkdirs()
        if (paired) seed("mac-peer.json", """{"nodeId":"$nodeId"}""")
        seed("sidecar/trust.json")
        seed("sidecar/node.key")
        seed("tool_policy.preferences_pb")
        seed("store-key.enc")
        seed("voiceprint.enc")
        seed("models/gemma4-e4b.task")
        preferences = listOf(FakePreferenceBackend(mapOf("a" to "b")), FakePreferenceBackend())
        return LocalDataEraser(
            filesDir = filesDir,
            preferences = preferences,
            revoker = revoker,
            liveStores = listOf(ClearableStore { cleared += "tools" }, ClearableStore { cleared += "sync" }),
            unpairStores = listOf(ClearableStore { cleared += "outbox" }),
            vaultLock = vaultLock,
        )
    }

    // A promote of a pending rotation key renames under this lock. An erase deleting both blobs
    // behind its back could leave the Mac holding a key that exists nowhere.
    @Test
    fun theKeyBlobsAreDeletedOnlyUnderTheVaultLock() =
        runBlocking {
            val lock = Mutex()
            val subject = eraser(vaultLock = lock)
            seed("store-key.enc.pending")
            lock.lock()

            val erasing = launch(Dispatchers.Default) { subject.eraseEverything() }
            delay(200)
            assertTrue("held back by the vault lock", File(filesDir, "store-key.enc.pending").exists())
            assertTrue(File(filesDir, "store-key.enc").exists())

            lock.unlock()
            erasing.join()
            assertFalse(File(filesDir, "store-key.enc.pending").exists())
            assertFalse(File(filesDir, "store-key.enc").exists())
        }

    private fun seed(
        path: String,
        contents: String = "x",
    ) = File(filesDir, path).writeText(contents)

    private fun exists(path: String) = File(filesDir, path).exists()

    @Test
    fun unpairRevokesThePeerAndDropsOnlyThePairing() =
        runBlocking {
            val subject = eraser()

            subject.unpair()

            assertEquals(listOf(nodeId), revoked)
            assertFalse("the dialed Mac must be forgotten", exists("mac-peer.json"))
            assertTrue(
                "the sidecar owns trust.json; a delete behind it resurrects the peer",
                exists("sidecar/trust.json"),
            )
            assertTrue("this phone keeps its own identity", exists("sidecar/node.key"))
            assertTrue("tool toggles survive a re-pair", exists("tool_policy.preferences_pb"))
            assertTrue("the store key survives a re-pair", exists("store-key.enc"))
            assertTrue("the voice-match set survives a re-pair", exists("voiceprint.enc"))
            assertEquals(0, preferences.sumOf { it.clears })
            assertEquals("only the outbox goes with the pairing", listOf("outbox"), cleared)
        }

    @Test
    fun unpairingEmptiesTheOutboxSoARecordNeverReachesAnotherMac() =
        runBlocking {
            val subject = eraser()

            subject.unpair()

            assertEquals(listOf("outbox"), cleared.filter { it == "outbox" })
        }

    @Test
    fun eraseEverythingEmptiesTheOutboxToo() =
        runBlocking {
            val subject = eraser()

            subject.eraseEverything()

            assertTrue("outbox" in cleared)
        }

    @Test
    fun unpairStillForgetsTheMacWhenTheSidecarRefusesTheRevoke() =
        runBlocking {
            // A sidecar that is down, or that has already forgotten the peer, must not strand the
            // user on a pairing they asked to drop.
            val subject = eraser(revoker = { error("sidecar is down") })

            subject.unpair()

            assertFalse(exists("mac-peer.json"))
        }

    @Test
    fun unpairingAnUnpairedPhoneRevokesNothing() =
        runBlocking {
            val subject = eraser(paired = false)

            subject.unpair()

            assertTrue(revoked.isEmpty())
        }

    @Test
    fun eraseEverythingClearsEveryAppStore() =
        runBlocking {
            val subject = eraser()

            subject.eraseEverything()

            assertEquals(listOf(nodeId), revoked)
            assertFalse(exists("mac-peer.json"))
            // The tool store was emptied through its own API into explicit "off" records, which
            // must outlive a process death until they sync, or the Mac's older "on" rows would
            // switch the tools back on (sync.md 7.4). Deleting the file would lose them.
            assertTrue("the recorded tool offs survive the erase", exists("tool_policy.preferences_pb"))
            assertFalse("the store key blob goes with a full erase", exists("store-key.enc"))
            assertFalse("the sealed voice-match set goes with a full erase", exists("voiceprint.enc"))
            assertEquals(listOf("outbox", "tools", "sync"), cleared)
            assertEquals(preferences.size, preferences.sumOf { it.clears })
            assertTrue(preferences.all { it.keys.isEmpty() })
        }

    @Test
    fun eraseEverythingKeepsTheIdentityAndTheDownloadedModel() =
        runBlocking {
            val subject = eraser()

            subject.eraseEverything()

            assertTrue("rotating a live sidecar identity is not a settings action", exists("sidecar/node.key"))
            assertTrue("a multi-gigabyte download is not thrown away silently", exists("models/gemma4-e4b.task"))
        }

    @Test
    fun erasingTwiceIsHarmless() =
        runBlocking {
            val subject = eraser()

            subject.eraseEverything()
            subject.eraseEverything()

            assertFalse(exists("mac-peer.json"))
        }

    @Test
    fun theRealEraserClearsEveryPreferenceFileTheAppWrites() {
        // forContext needs a Context, so the lists it is built from are pinned here instead: a
        // preference file missing from this list survives an erase (the blocked-grant memory
        // would keep a tool's "open settings to allow" state after a reset, for one).
        assertEquals(
            listOf(
                AppPreferencesStore.FILE,
                AppPreferencesStore.CHAT_FILE,
                VoicePreferencesStore.FILE,
                OnboardingCompletionStore.FILE,
                BlockedGrantStore.FILE,
                ContactHistoryStore.FILE,
                PreferenceRotationStateStore.FILE,
                FileDiagnosticsLog.PREFS_FILE,
                PreferenceMacTranscriptionPolicy.FILE,
            ),
            LocalDataEraser.PREFERENCE_FILES,
        )
    }

    @Test
    fun theRealEraserDropsTheStoreKeyAndKeepsTheToolPolicy() {
        assertEquals(
            listOf(
                AndroidStoreKeyVault.BLOB_FILE,
                AndroidStoreKeyVault.PENDING_BLOB_FILE,
                AndroidVoiceprintVault.BLOB_FILE,
                FileDiagnosticsLog.FILE_NAME,
                WrappedFileLocalTurnStore.FILE_NAME,
            ),
            LocalDataEraser.ERASABLE_FILES,
        )
        assertFalse(
            "the erase's tool offs must outlive a process death until they sync",
            ToolPolicyStore.FILE_NAME in LocalDataEraser.ERASABLE_FILES,
        )
    }

    @Test
    fun eraseEverythingWipesTheDiagnosticsLogFileMemoryAndPausedFlag() =
        runBlocking {
            filesDir = tmp.newFolder("files")
            val prefs = FakePreferenceBackend()
            val log =
                FileDiagnosticsLog(
                    file = File(filesDir, FileDiagnosticsLog.FILE_NAME),
                    prefs = prefs,
                    scope = CoroutineScope(Dispatchers.Unconfined),
                    clock = { 1_000L },
                )
            log.record(
                WakeEvent(1_000L, WakeKind.NEAR_MISS, peakScore = 0.2f, threshold = 0.3f, matchScore = null),
            )
            log.flush()
            assertTrue(exists(FileDiagnosticsLog.FILE_NAME))
            log.setEnabled(false)
            val leftover = File(filesDir, "diagnostics-77.tmp").apply { writeText("{}") }

            LocalDataEraser(
                filesDir = filesDir,
                preferences = listOf(prefs),
                liveStores = LocalDataEraser.diagnosticsStores(log),
            ).eraseEverything()

            assertFalse(exists(FileDiagnosticsLog.FILE_NAME))
            assertFalse("a crashed rewrite's temp copy must not survive an erase", leftover.exists())
            assertTrue(log.snapshot().isEmpty())
            assertTrue("erase returns logging to its default, on", log.enabled.value)
            assertEquals(1, prefs.clears)
        }

    @Test
    fun eraseEverythingEmptiesTheContactHistory() =
        runBlocking {
            // The history (whom sotto texted or called) is a preference file with no cache, so the
            // erase's clear of that file is what empties it.
            filesDir = tmp.newFolder("files")
            val historyPrefs = FakePreferenceBackend()
            val history = ContactHistoryStore(historyPrefs)
            history.record("mom")

            LocalDataEraser(filesDir = filesDir, preferences = listOf(historyPrefs)).eraseEverything()

            assertTrue(history.uses().isEmpty())
        }
}
