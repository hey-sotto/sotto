// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

/**
 * The fixed `error.code` tokens the sidecar answers a control request with (docs/specs/transport.md
 * section 2.4), plus the one the phone raises itself before dialing. Callers switch on these,
 * never on a message.
 */
object SidecarErrorCode {
    /** No trusted peer: the phone is unpaired (raised by the phone) or the sidecar has none. */
    const val NOT_PAIRED = "not_paired"
    const val PEER_NOT_ALLOWED = "peer_not_allowed"
    const val PEER_REVOKED = "peer_revoked"
    const val DIAL_FAILED = "dial_failed"
    const val DIAL_TIMEOUT = "dial_timeout"
    const val TUNNEL_CLOSED = "tunnel_closed"
    const val INTERNAL = "internal"
}
