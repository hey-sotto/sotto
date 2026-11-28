// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools.control

import com.doyledit.sotto.transport.SidecarErrorCode

/**
 * Opens a fresh [ControlStream] to the paired Mac (docs/specs/tools.md section 3.1). The
 * tool-loop controller calls this on connect and on every reconnect, so an implementation
 * resolves the peer to dial each time (a re-pair is picked up on the next open). It throws
 * when no stream can be opened (no paired Mac, or the sidecar rejects the dial); the
 * controller treats that as a transient failure and retries after its reconnect delay.
 */
fun interface ControlStreamOpener {
    /**
     * Open one control stream to the trusted Mac.
     *
     * Returns:
     *     The opened [ControlStream], already carrying framed [ControlMessage]s.
     * @throws ControlStreamException if no stream can be opened.
     */
    suspend fun open(): ControlStream
}

/**
 * Build a [ControlStreamOpener] over the sidecar dialer (docs/specs/tools.md section 3.1,
 * transport spec 2.2). It resolves the paired Mac NodeId lazily on each open through
 * [macNodeId], so a phone that pairs after the loop starts is dialed on the next reconnect,
 * then opens the `sotto/ctrl/1` control stream through [client].
 *
 * Arguments:
 *     client: The dialer that opens the control stream to a given NodeId.
 *     macNodeId: Supplies the Mac NodeId to dial, or null when the phone has not paired.
 *
 * Returns:
 *     A [ControlStreamOpener] that throws [ControlStreamException] when unpaired.
 */
fun sidecarControlStreamOpener(
    client: SidecarControlStreamClient,
    macNodeId: () -> String?,
): ControlStreamOpener =
    ControlStreamOpener {
        val nodeId = macNodeId() ?: throw ControlStreamException("no paired Mac to dial", SidecarErrorCode.NOT_PAIRED)
        client.open(nodeId).stream
    }
