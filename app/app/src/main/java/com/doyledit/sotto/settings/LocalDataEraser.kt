// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.settings

import android.content.Context
import com.doyledit.sotto.diagnostics.DiagnosticsLog
import com.doyledit.sotto.diagnostics.FileDiagnosticsLog
import com.doyledit.sotto.outbox.LocalTurnOutboxes
import com.doyledit.sotto.outbox.WrappedFileLocalTurnStore
import com.doyledit.sotto.storekey.AndroidStoreKeyVault
import com.doyledit.sotto.storekey.PreferenceRotationStateStore
import com.doyledit.sotto.sync.SyncGraph
import com.doyledit.sotto.tools.ContactHistoryStore
import com.doyledit.sotto.transport.LocalSocketConnector
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.transport.SidecarHost
import com.doyledit.sotto.transport.SidecarTrustClient
import com.doyledit.sotto.ui.onboarding.OnboardingCompletionStore
import com.doyledit.sotto.ui.tools.BlockedGrantStore
import com.doyledit.sotto.voice.VoicePreferencesStore
import com.doyledit.sotto.voice.enroll.AndroidVoiceprintVault
import com.doyledit.sotto.voice.macstt.PreferenceMacTranscriptionPolicy
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.io.File

/** Revokes a peer's trust on the local sidecar; unit tests supply a recording fake. */
fun interface TrustRevoker {
    /**
     * Revoke [nodeId], tearing down any live connection it holds.
     *
     * Arguments:
     *     nodeId: The peer's NodeId, lowercase hex.
     */
    suspend fun revoke(nodeId: String)
}

/**
 * A process-lifetime store that has to be emptied through its own API, because it holds its
 * data in memory and would not notice its backing file being deleted.
 */
fun interface ClearableStore {
    /** Empty the store. */
    suspend fun clear()
}

/**
 * The settings screen's two destructive actions (issue #299).
 *
 * [unpair] forgets the Mac: it revokes the peer on the sidecar, which both persists the
 * revocation and tears down any live connection (docs/specs/transport.md section 5.3), then
 * deletes the pinned peer every dial path reads. `trust.json` is deliberately not deleted: the
 * sidecar owns that file, holds it in memory, and rewrites it whole on the next pairing, so a
 * delete behind its back would silently restore the old peer. Nothing else goes, so a user who
 * just wants to re-pair keeps their tool toggles and preferences.
 *
 * [eraseEverything] additionally empties the live tool-policy and sync stores, drops the
 * wrapped store-encryption key blob and the sealed voice-match set (`voiceprint.enc`), and clears
 * every preference file, returning the app to
 * its fresh-install state (including first-run onboarding). The one file kept is the tool
 * policy: erasing records every tool as an explicit "off" there, which has to survive until
 * it syncs so the Mac's older "on" rows cannot switch the tools back on (sync.md 7.4). Dropping the
 * store-key blob is safe as a plain file delete because the vault caches no key in memory and
 * regenerates on its next use; it is also the recovery path if the Keystore state changed and
 * the old blob can no longer be unwrapped (issue #363).
 *
 * Two things are deliberately never touched. `node.key` is this phone's own iroh identity, not
 * the pairing's, and rotating it under a live sidecar would pull the endpoint out from under the
 * running process. The on-device model bundle is a multi-gigabyte download; silently throwing it
 * away is not what "erase my data" asks for.
 *
 * Arguments:
 *     filesDir: The app's private files directory.
 *     preferences: Every preference file the app writes, cleared by [eraseEverything].
 *     revoker: Revokes the paired Mac on the sidecar.
 *     liveStores: The in-memory stores [eraseEverything] must empty through their own API.
 *     unpairStores: The stores emptied when the Mac is forgotten, by [unpair] and so by
 *         [eraseEverything] too (the outbox: a record made for one Mac never reaches another).
 *     vaultLock: The lock the key vault takes for every write to its blobs. The blob deletes run
 *         under it, so an erase cannot interleave with a promote of a pending rotation key.
 */
class LocalDataEraser(
    private val filesDir: File,
    private val preferences: List<PreferenceBackend>,
    private val revoker: TrustRevoker = TrustRevoker {},
    private val liveStores: List<ClearableStore> = emptyList(),
    private val unpairStores: List<ClearableStore> = emptyList(),
    private val vaultLock: Mutex = Mutex(),
) {
    /** Forget the paired Mac, leaving every other local store intact. */
    suspend fun unpair() {
        val peerFile = File(filesDir, MacPeerStore.FILE_NAME)
        // The peer file is the only record of which NodeId to revoke, so read it first. A
        // sidecar that is down or has already forgotten the peer must not strand the user on a
        // pairing they asked to drop, so the local half runs either way.
        MacPeerStore(peerFile).load()?.nodeId?.let { nodeId ->
            runCatching { revoker.revoke(nodeId) }
                .exceptionOrNull()
                ?.let { failure -> if (failure is CancellationException) throw failure }
        }
        peerFile.delete()
        unpairStores.forEach { it.clear() }
    }

    /** Forget the Mac and clear every local store this app owns. */
    suspend fun eraseEverything() {
        unpair()
        // Emptied through their own API before their files go, since each is a process
        // singleton that would otherwise keep serving what it already read.
        liveStores.forEach { it.clear() }
        vaultLock.withLock { ERASABLE_FILES.forEach { File(filesDir, it).delete() } }
        preferences.forEach(PreferenceBackend::clear)
    }

    companion object {
        // The diagnostics log is a process singleton holding its events in memory, so it also goes
        // through liveStores (diagnosticsStores): deleting the file alone would leave the list and
        // any batched, unwritten events behind.
        // The tool-policy file is not here: its store records every tool as an explicit
        // "off" on erase, and those records must outlive a process death until they sync,
        // or the Mac's older "on" rows would switch the tools back on (sync.md 7.4).
        // The store-key blob, and the sealed voice-match set (the owner's voice, which an erase
        // must not leave behind; the vault reads the file on every use, so a delete is enough).
        internal val ERASABLE_FILES =
            listOf(
                AndroidStoreKeyVault.BLOB_FILE,
                AndroidStoreKeyVault.PENDING_BLOB_FILE,
                AndroidVoiceprintVault.BLOB_FILE,
                FileDiagnosticsLog.FILE_NAME,
                // The queue of phone-handled exchanges not yet reported to the Mac (what the owner said).
                WrappedFileLocalTurnStore.FILE_NAME,
            )

        /** Every preference file the app writes; [forContext] clears each one on erase. */
        internal val PREFERENCE_FILES =
            listOf(
                AppPreferencesStore.FILE,
                AppPreferencesStore.CHAT_FILE,
                VoicePreferencesStore.FILE,
                OnboardingCompletionStore.FILE,
                BlockedGrantStore.FILE,
                // sotto's own count of whom it texted or called (issue #450), which ranks the
                // contact names the recognizer is biased toward.
                ContactHistoryStore.FILE,
                // What a finished key rotation still owes (a confirm, a backup): booleans only.
                PreferenceRotationStateStore.FILE,
                // The diagnostics switch (issue #464).
                FileDiagnosticsLog.PREFS_FILE,
                // Whether dictation may go to the Mac, and whether its notice was seen (a wipe restores both defaults).
                PreferenceMacTranscriptionPolicy.FILE,
            )

        /**
         * The live-store entry that wipes [log]: empties its memory and file, then switches it
         * back on so the in-memory flag matches the cleared preference file.
         *
         * Arguments:
         *     log: The process's diagnostics log.
         */
        internal fun diagnosticsStores(log: DiagnosticsLog): List<ClearableStore> =
            listOf(
                ClearableStore {
                    log.clear()
                    log.setEnabled(true)
                },
            )

        /** The eraser over this app's real stores. */
        fun forContext(context: Context): LocalDataEraser {
            val app = context.applicationContext
            val trust = SidecarTrustClient(LocalSocketConnector(SidecarHost.socketPath(app)))
            val syncGraph = SyncGraph.getInstance(app)
            return LocalDataEraser(
                filesDir = app.filesDir,
                preferences = PREFERENCE_FILES.map { PreferenceBackend.forFile(app, it) },
                revoker = { nodeId -> trust.revoke(nodeId) },
                vaultLock = AndroidStoreKeyVault.fileMutex,
                unpairStores = listOf(ClearableStore { LocalTurnOutboxes.forContext(app).clear() }),
                liveStores =
                    listOf(
                        // Records every tool off and writes the offs through the outbox, then
                        // empties the sync mirror keeping only those offs: the chats and projects
                        // the Mac sent live only in memory (docs/specs/sync.md section 1), and no
                        // other unpushed phone record may reach the next paired Mac.
                        ClearableStore { syncGraph.eraseLocalState() },
                    ) + diagnosticsStores(DiagnosticsLog.get(app)),
            )
        }
    }
}
