// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import android.content.Context
import java.io.File

/**
 * Brings up the in-process dial sidecar once per process: prepares its private
 * state directory, seeds the trust store with the Mac it should dial, and starts
 * the native bridge listening on a Unix socket under the app's files dir.
 *
 * The trust seed stands in for SAS pairing during bring-up (see [DevMacPeer]).
 */
object SidecarHost {
    const val SOCKET_NAME = "sidecar.sock"
    private const val STATE_DIR_NAME = "sidecar"

    @Volatile
    private var started = false

    /** Absolute path of the sidecar control socket for a given context. */
    fun socketPath(context: Context): String = File(context.filesDir, SOCKET_NAME).absolutePath

    /** Start the sidecar if it is not already running in this process. */
    @Synchronized
    fun start(context: Context) {
        if (started) return
        val stateDir = File(context.filesDir, STATE_DIR_NAME).apply { mkdirs() }
        seedTrust(stateDir)
        // A stale socket from a prior process would block the bind; clear it.
        File(context.filesDir, SOCKET_NAME).delete()
        SidecarBridge.start(context, socketPath(context), stateDir.absolutePath)
        started = true
    }

    /** Write a trust store trusting the dev Mac, unless one already exists. */
    private fun seedTrust(stateDir: File) {
        val trustFile = File(stateDir, "trust.json")
        if (trustFile.exists()) return
        val addedAt = System.currentTimeMillis() / MILLIS_PER_SECOND
        trustFile.writeText(
            """{"version":1,"peers":[{"node_id":"${DevMacPeer.NODE_ID}",""" +
                """"label":"dev-mac","role":"listener","added_at":$addedAt,""" +
                """"added_via":"dev-seed","revoked":false,"revoked_at":null}]}""",
        )
    }

    private const val MILLIS_PER_SECOND = 1000L
}
