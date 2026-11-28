// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.outbox

import android.content.Context
import android.util.Log
import com.doyledit.sotto.diagnostics.LinkEventCollapser
import com.doyledit.sotto.storekey.AndroidKeystoreKek
import com.doyledit.sotto.storekey.IdentityKeyWrapper
import com.doyledit.sotto.storekey.KeyWrapper
import com.doyledit.sotto.storekey.sweepTempFiles
import com.doyledit.sotto.transport.LocalSocketConnector
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.transport.SidecarHost
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import java.io.File

/**
 * The one process-wide [LocalTurnOutbox], like `ToolLoop`: the wake overlay's ViewModel and the
 * app's share it, and it outlives both, so a record queued by a session that has ended still goes.
 *
 * The queue is sealed at rest with a Keystore KEK (falling back to an unwrapped blob where the
 * Keystore is unusable, as the voiceprint does). It holds what the owner said, so it is never
 * written as plaintext on a phone whose Keystore works, and erase deletes it.
 */
object LocalTurnOutboxes {
    private const val TAG = "SottoOutbox"
    private const val KEK_ALIAS = "sotto_local_turns_kek"
    private const val TEMP_PREFIX = "local-turns"

    @Volatile private var instance: LocalTurnOutbox? = null

    /** The outbox for this process. */
    fun forContext(context: Context): LocalTurnOutbox =
        instance ?: synchronized(this) { instance ?: build(context.applicationContext).also { instance = it } }

    private fun build(app: Context): LocalTurnOutbox {
        // Before the first write in this process, so any temp file is a leftover.
        sweepTempFiles(app.filesDir, TEMP_PREFIX)
        val peers = MacPeerStore.forContext(app)
        val store = WrappedFileLocalTurnStore(File(app.filesDir, WrappedFileLocalTurnStore.FILE_NAME), usableWrapper())
        return LocalTurnOutbox(
            store = store,
            transport =
                TunnelingLocalTurnTransport(
                    LocalSocketConnector(SidecarHost.socketPath(app)),
                    peers::load,
                    linkEvents = LinkEventCollapser.dataPlane(app),
                ),
            peerId = { peers.load()?.nodeId },
            appVersion = versionOf(app),
            scope = CoroutineScope(SupervisorJob() + Dispatchers.Default),
            io = Dispatchers.IO,
            // Fixed words and counts only: never a transcript, id or name.
            log = { Log.w(TAG, it) },
        )
    }

    private fun versionOf(app: Context): Int =
        runCatching { app.packageManager.getPackageInfo(app.packageName, 0).longVersionCode.toInt() }.getOrDefault(0)

    private fun usableWrapper(): KeyWrapper =
        runCatching { AndroidKeystoreKek.provenWrapper(KEK_ALIAS, reset = false) }
            .recoverCatching { AndroidKeystoreKek.provenWrapper(KEK_ALIAS, reset = true) }
            .getOrElse {
                Log.w(TAG, "Keystore unusable for the outbox; storing it unwrapped", it)
                IdentityKeyWrapper
            }
}
