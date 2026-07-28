// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flowOf

/**
 * The state of the iroh link between the phone and the Mac (docs/specs/transport.md
 * sections 1 and 2.6).
 *
 * [Connecting] is the honest state before anything has confirmed the link either way:
 * at launch before the first check, and on a phone that has not paired yet and so has
 * no Mac to reach. [Online] means a trusted tunnel to the Mac is up and the
 * orchestrator behind it answered. [Offline] means the Mac could not be reached. The
 * conversation UI renders this and blocks sending only while [Offline], recovering on
 * its own when the link returns.
 */
enum class LinkStatus { Connecting, Online, Offline }

/**
 * Source of live [LinkStatus] updates. The conversation ViewModel collects this and
 * folds each change into its state, so the UI reflects the link.
 *
 * The real implementation is [ProbingLinkStatusSource], which answers the question the
 * chat plane actually cares about (can this phone reach the Mac right now) by probing
 * the orchestrator over the iroh tunnel; tests and previews supply a stub.
 */
fun interface LinkStatusSource {
    /**
     * Streams link-status changes.
     *
     * @return a cold flow of [LinkStatus] values, most recent last.
     */
    fun status(): Flow<LinkStatus>

    /**
     * Asks the source to re-check the link now rather than on its own schedule. The
     * conversation calls this when a turn fails (the link may have dropped since the last
     * check) and when the user taps the offline banner's retry. The default is a no-op, so
     * a canned or test source needs no extra wiring.
     */
    fun recheck() = Unit
}

/**
 * A canned [LinkStatusSource] that reports a single [LinkStatus.Online]. It backs the
 * previews and the convenience constructors that do not inject a transport, matching the
 * other chat stubs; production wires [ProbingLinkStatusSource].
 */
object StubLinkStatusSource : LinkStatusSource {
    override fun status(): Flow<LinkStatus> = flowOf(LinkStatus.Online)
}
