// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import android.content.Context

/**
 * The JNI bridge to the in-process dial sidecar (`libsotto_sidecar.so`).
 *
 * iroh on Android needs the app's JNI context, so the dial sidecar runs embedded in
 * this process rather than as a standalone binary (transport spec section 2.6).
 * [start] hands the native side the app `Context`, a control-socket path, and a
 * state directory; the sidecar then serves that socket for the process lifetime on
 * its own thread. Safe to call once per process.
 */
object SidecarBridge {
    init {
        System.loadLibrary("sotto_sidecar")
    }

    private external fun nativeStart(
        context: Context,
        socketPath: String,
        stateDir: String,
    ): Int

    /**
     * Start the dial sidecar in this process.
     *
     * @param context any Android context; the application context is used for iroh.
     * @param socketPath absolute path for the sidecar's Unix control socket.
     * @param stateDir directory for the sidecar's key and trust store.
     * @return 0 on success, or a small non-zero code on a startup argument fault.
     */
    fun start(
        context: Context,
        socketPath: String,
        stateDir: String,
    ): Int = nativeStart(context.applicationContext, socketPath, stateDir)
}
