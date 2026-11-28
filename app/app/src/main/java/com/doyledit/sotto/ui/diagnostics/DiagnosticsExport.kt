// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.diagnostics

import android.content.Context
import android.net.Uri
import androidx.activity.compose.ManagedActivityResultLauncher
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.platform.LocalContext
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** What the export's create-document dialog is told the file is. */
private const val EXPORT_MIME = "text/plain"

/**
 * Register the create-document launcher for the export. The text is held by the ViewModel; the
 * write runs off the main thread because the chosen place may be a network-backed folder.
 *
 * Arguments:
 *     viewModel: Receives the chosen place, or the news that the picker was backed out of.
 */
@Composable
internal fun rememberExportFile(viewModel: DiagnosticsViewModel): ManagedActivityResultLauncher<String, Uri?> {
    val context = LocalContext.current
    val current by rememberUpdatedState(viewModel)
    return rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument(EXPORT_MIME)) { uri ->
        if (uri == null) {
            // Backing out of the dialog wrote nothing and failed at nothing, so it reports nothing.
            current.exportCancelled()
        } else {
            current.writeExport { text -> withContext(Dispatchers.IO) { writeExport(context, uri, text) } }
        }
    }
}

private fun writeExport(
    context: Context,
    uri: Uri,
    text: String,
): Boolean =
    runCatching {
        // "wt" truncates a re-picked file; a provider that refuses it still takes "w" on the fresh document.
        val resolver = context.contentResolver
        val stream =
            runCatching { resolver.openOutputStream(uri, "wt") }
                .recoverCatching { resolver.openOutputStream(uri, "w") }
                .getOrThrow()
        checkNotNull(stream).use { it.write(text.toByteArray(Charsets.UTF_8)) }
    }.isSuccess
