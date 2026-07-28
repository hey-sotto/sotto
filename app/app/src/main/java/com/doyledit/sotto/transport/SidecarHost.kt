// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import android.content.Context
import java.io.File

/**
 * Brings up the in-process dial sidecar once per process: prepares its private
 * state directory and starts the native bridge listening on a Unix socket under the
 * app's files dir.
 *
 * Nothing is seeded into the trust store. Trust is written only by the SAS pairing
 * ceremony, which persists the Mac with `added_via: "pair-sas-v1"`
 * (docs/specs/transport.md sections 4.2 and 5.1); the sidecar treats an absent
 * `trust.json` as an empty store, so an unpaired phone simply trusts no one.
 */
object SidecarHost {
    const val SOCKET_NAME = "sidecar.sock"

    /** The sidecar's private state directory under the app's files dir. */
    const val STATE_DIR_NAME = "sidecar"

    /** The trust store the sidecar keeps in [STATE_DIR_NAME] (docs/specs/transport.md 5.1). */
    const val TRUST_FILE_NAME = "trust.json"

    @Volatile
    private var started = false

    /** Absolute path of the sidecar control socket for a given context. */
    fun socketPath(context: Context): String = File(context.filesDir, SOCKET_NAME).absolutePath

    /** Start the sidecar if it is not already running in this process. */
    @Synchronized
    fun start(context: Context) {
        if (started) return
        val stateDir = File(context.filesDir, STATE_DIR_NAME).apply { mkdirs() }
        // A stale socket from a prior process would block the bind; clear it.
        File(context.filesDir, SOCKET_NAME).delete()
        SidecarBridge.start(context, socketPath(context), stateDir.absolutePath)
        started = true
    }
}
