// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flowOf

/**
 * The state of the iroh link between the phone and the Mac, as surfaced by the
 * sidecar's `peer.connected` / `peer.disconnected` control events
 * (docs/specs/transport.md section 8).
 *
 * [Connecting] is the honest initial state before the sidecar has reported a peer.
 * [Online] means a trusted tunnel to the Mac is up and the orchestrator is reachable.
 * [Offline] means the link has dropped. The conversation UI renders this and blocks
 * sending only while [Offline], recovering on its own when the link returns.
 */
enum class LinkStatus { Connecting, Online, Offline }

/**
 * Source of live [LinkStatus] updates. The conversation ViewModel collects this and
 * folds each change into its state, so the UI reflects the link without polling.
 *
 * The real implementation subscribes to the sidecar control channel's peer events
 * (docs/specs/transport.md section 8); tests and the pre-transport build supply a stub.
 */
fun interface LinkStatusSource {
    /**
     * Streams link-status changes.
     *
     * @return a cold flow of [LinkStatus] values, most recent last.
     */
    fun status(): Flow<LinkStatus>
}

/**
 * A canned [LinkStatusSource] that reports a single [LinkStatus.Online], standing in
 * until the sidecar client can report real peer events. It lets the conversation
 * screen run before the transport lands, matching the other chat stubs.
 */
object StubLinkStatusSource : LinkStatusSource {
    override fun status(): Flow<LinkStatus> = flowOf(LinkStatus.Online)
}
