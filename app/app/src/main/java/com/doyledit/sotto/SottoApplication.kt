// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto

import android.app.Application
import com.doyledit.sotto.transport.SidecarHost

/**
 * The application entry point. Starts the in-process dial sidecar on launch so the
 * iroh transport to the Mac is up before the first turn (transport spec 2.6).
 */
class SottoApplication : Application() {
    override fun onCreate() {
        super.onCreate()
        SidecarHost.start(this)
    }
}
