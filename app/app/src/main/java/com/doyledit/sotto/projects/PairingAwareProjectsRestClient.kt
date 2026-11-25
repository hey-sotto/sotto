// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.projects

import com.doyledit.sotto.diagnostics.LinkEventCollapser
import com.doyledit.sotto.transport.LocalSocketConnector
import com.doyledit.sotto.transport.MacPeer

/**
 * The project client resolved against the pairing state on every call, for the same reason
 * as the pairing-aware chat clients: the ViewModel outlives a trip to the pairing screen.
 *
 * @property socketPath the in-process sidecar's control socket path.
 * @property macPeer reads the currently paired Mac, or null when unpaired.
 * @property linkEvents where each request's outcome is recorded in the diagnostics log.
 */
class PairingAwareProjectsRestClient(
    private val socketPath: String,
    private val macPeer: () -> MacPeer?,
    private val linkEvents: LinkEventCollapser = LinkEventCollapser.None,
) : ProjectsRestClient {
    /** The client this call runs against, for the pairing state right now. */
    fun delegate(): ProjectsRestClient =
        macPeer()?.let { TunnelingProjectsRestClient(LocalSocketConnector(socketPath), it, linkEvents = linkEvents) }
            ?: StubProjectsRestClient

    override suspend fun list(): List<ProjectInfo> = delegate().list()

    override suspend fun find(id: String): ProjectInfo? = delegate().find(id)

    override suspend fun create(name: String): ProjectInfo = delegate().create(name)

    override suspend fun rename(
        id: String,
        name: String,
    ): ProjectInfo = delegate().rename(id, name)

    override suspend fun setInstructions(
        id: String,
        text: String?,
    ): ProjectInfo = delegate().setInstructions(id, text)

    override suspend fun delete(id: String) = delegate().delete(id)

    override suspend fun notes(id: String): NotesView = delegate().notes(id)

    override suspend fun editNote(
        id: String,
        content: String,
    ): NoteInfo = delegate().editNote(id, content)

    override suspend fun deleteNote(id: String) = delegate().deleteNote(id)
}
