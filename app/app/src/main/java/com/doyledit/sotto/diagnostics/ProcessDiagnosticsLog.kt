// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import android.content.Context
import com.doyledit.sotto.settings.PreferenceBackend
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import java.io.File

/** Builds the one [FileDiagnosticsLog] this process shares. */
internal object ProcessDiagnosticsLog {
    @Volatile
    private var instance: FileDiagnosticsLog? = null

    /** The log if something already built it, else null. Never builds it, so it is safe on the main thread. */
    fun peek(): FileDiagnosticsLog? = instance

    fun get(context: Context): FileDiagnosticsLog {
        val app = context.applicationContext
        return instance ?: synchronized(this) {
            instance ?: FileDiagnosticsLog(
                file = File(app.filesDir, FileDiagnosticsLog.FILE_NAME),
                prefs = PreferenceBackend.forFile(app, FileDiagnosticsLog.PREFS_FILE),
                scope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
                clock = System::currentTimeMillis,
            ).also { instance = it }
        }
    }
}
