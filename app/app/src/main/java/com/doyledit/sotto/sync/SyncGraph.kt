// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import android.content.Context
import com.doyledit.sotto.diagnostics.AndroidDeviceContextSource
import com.doyledit.sotto.diagnostics.DiagnosticsLog
import com.doyledit.sotto.projects.ProjectsClient
import com.doyledit.sotto.tools.ToolLoop
import com.doyledit.sotto.tools.ToolPolicyWriteThrough
import com.doyledit.sotto.transport.LocalSocketConnector
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.transport.SidecarHost
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob

/**
 * The process-scoped sync graph (docs/specs/sync.md sections 1 and 10). One mirror, one
 * outbox, and one [SyncEngine] per process, so the conversation workspace, the Tools screen,
 * and the foreground service all read and write the same replicated state. Each session
 * reports to a [ToolToggleSync], which keeps the Tools-screen toggles and the replicated
 * `tool_toggle` rows in step both ways.
 *
 * A process singleton for the same reason [com.doyledit.sotto.tools.ToolLoop] is: two
 * mirrors would mean two cursors and two views of the same chat. The engine itself is not
 * started here; [com.doyledit.sotto.ToolLoopService] runs it in a scope it owns and cancels,
 * so no session outlives the service.
 *
 * Arguments:
 *     context: Any context; the application context is retained.
 */
class SyncGraph private constructor(context: Context) {
    private val appContext = context.applicationContext

    // This phone's iroh endpoint id, learned from the sidecar on the first successful greet
    // and reused as the last-write-wins tiebreaker on every local write after that.
    @Volatile
    private var deviceId: String = ""

    /** The phone's offline-first mirror of the Mac's canonical store. */
    val mirror: SyncMirror = InMemorySyncMirror()

    /** The local write path: every phone-authored record goes through here. */
    val outbox: SyncOutbox = SyncOutbox(mirror) { deviceId }

    /** Reads projects and transcripts out of the mirror for the conversation workspace. */
    val projects: ProjectsClient = SyncProjectsClient(mirror)

    /** Replicates a Tools-screen toggle as a `tool_toggle` row (sync.md section 7.4). */
    val toolPolicyWriteThrough: ToolPolicyWriteThrough = SyncToolPolicyWriteThrough(outbox)

    /**
     * Reconciles the Tools-screen toggles with the mirror after each drain and on each Mac
     * record, and erases them for the settings reset. Lazy because the store lives in
     * ToolLoop, which itself reads this graph's write-through while it is built; by the
     * first session both graphs exist.
     */
    val toolToggles: ToolToggleSync by lazy {
        val toolLoop = ToolLoop.getInstance(appContext)
        // The cached catalog names every tool the Mac may hold a row for, so an erase records
        // them off even when neither the store nor the mirror has seen them yet.
        ToolToggleSync(toolLoop.policyStore, mirror, outbox, toolLoop.catalogSource::cachedNames) { deviceId }
    }

    // Refreshes the cached tool catalog once per drained session, off the session's own path.
    // Process-lifetime scope: each refresh is one short request and dies with the process.
    private val refreshScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    private val catalogRefreshing: SyncSessionListener by lazy {
        CatalogRefreshingListener(toolToggles, refreshScope, ToolLoop.getInstance(appContext).catalogSource::refresh)
    }

    /**
     * The sync half of the settings "erase everything": record every tool toggle off and
     * write the offs through the outbox, then empty the mirror keeping only those offs, so
     * no other unpushed record or dead letter reaches the next paired Mac.
     */
    suspend fun eraseLocalState() {
        // End the live session first and hold new ones off, so nothing the pre-erase session
        // still has in flight (a late push_ack, a buffered batch) writes into the erased state.
        engine.withSessionsPaused { toolToggles.erase() }
    }

    /**
     * Drives the session to the Mac; run in the foreground service's scope. The peer is
     * resolved per dial rather than captured, so pairing mid-session takes effect on the
     * next reconnect instead of the next launch.
     */
    val engine: SyncEngine =
        SyncEngine(
            opener =
                SidecarSyncStreamClient(
                    connector = LocalSocketConnector(SidecarHost.socketPath(appContext)),
                    macPeer = { MacPeerStore.forContext(appContext).load() },
                    onDeviceId = { deviceId = it },
                ),
            sessionFactory = { stream -> SyncSession(stream, mirror, outbox, listener = catalogRefreshing) },
            diagnostics = DiagnosticsLog.get(appContext),
            deviceContext = AndroidDeviceContextSource(appContext),
        )

    companion object {
        @Volatile
        private var instance: SyncGraph? = null

        /** The process-wide sync graph, built on first use. */
        fun getInstance(context: Context): SyncGraph =
            instance ?: synchronized(this) {
                instance ?: SyncGraph(context).also { instance = it }
            }
    }
}
