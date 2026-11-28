// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import com.doyledit.sotto.chat.RestHttpException
import com.doyledit.sotto.chat.TunnelingChatCompletionsClient
import com.doyledit.sotto.chat.UnpairedChatCompletionsClient
import com.doyledit.sotto.projects.MacNotPairedException
import com.doyledit.sotto.sync.SyncStreamException
import com.doyledit.sotto.tools.control.ControlStreamException
import com.doyledit.sotto.transport.SidecarErrorCode
import kotlinx.coroutines.TimeoutCancellationException
import java.io.IOException
import java.net.ConnectException
import java.net.SocketTimeoutException

/**
 * Turns a thrown error into the closed [LinkFailure] class the log keeps. It reads the exception
 * TYPE and the HTTP status only. The message is never read, so a URL, a node id or a name that an
 * error happens to carry cannot reach the log.
 *
 * A control or sync dial failure carries the sidecar's fixed `error.code` (or the phone's own
 * `not_paired`), which [fromSidecarCode] maps to a class. [LinkFailure.SIDECAR_DOWN] means the
 * sidecar reported an internal fault or gave no code, not that the Mac is off.
 */
object LinkFailureMapper {
    /**
     * Classify [error].
     *
     * Arguments:
     *     error: The failure a dial, probe or stream ended with.
     *
     * Returns:
     *     The failure class, and the HTTP status when the class is [LinkFailure.HTTP_STATUS],
     *     otherwise null.
     */
    fun map(error: Throwable): Pair<LinkFailure, Int?> =
        when (error) {
            is RestHttpException -> LinkFailure.HTTP_STATUS to error.status
            is MacNotPairedException -> LinkFailure.NOT_PAIRED to null
            is TimeoutCancellationException, is SocketTimeoutException -> LinkFailure.TIMEOUT to null
            is ConnectException -> LinkFailure.REFUSED to null
            is ControlStreamException -> fromSidecarCode(error.code) to null
            is SyncStreamException -> fromSidecarCode(error.code) to null
            is IOException -> LinkFailure.DROPPED to null
            else -> LinkFailure.OTHER to null
        }

    /**
     * Classify a failed chat turn from the fixed code on its `StreamEvent.Failed`. The code is
     * looked up and never copied, and the message is never read, so a hostile or odd value cannot
     * reach the log. The link event for the same failure carries the precise cause; this is the
     * turn's own coarse class.
     *
     * Arguments:
     *     code: The failure's code, or null when the turn died with none.
     *
     * Returns:
     *     The failure class; [LinkFailure.OTHER] for a code this build does not know.
     */
    fun fromTurnFailure(code: String?): LinkFailure =
        when (code) {
            null, TunnelingChatCompletionsClient.MAC_UNREACHABLE -> LinkFailure.DROPPED
            UnpairedChatCompletionsClient.NOT_PAIRED -> LinkFailure.NOT_PAIRED
            TunnelingChatCompletionsClient.MAC_HTTP_ERROR,
            TunnelingChatCompletionsClient.ORCHESTRATOR_LOCKED,
            TunnelingChatCompletionsClient.CHAT_GONE,
            -> LinkFailure.HTTP_STATUS
            else -> LinkFailure.OTHER
        }

    /**
     * Classify a refused data tunnel from the code in the sidecar's reply: a refusal that carried
     * no code is [LinkFailure.REFUSED], otherwise [fromSidecarCode].
     *
     * Arguments:
     *     code: The token, or null when the reply had none.
     *
     * Returns:
     *     The failure class.
     */
    fun fromTunnelRefusal(code: String?): LinkFailure = if (code == null) LinkFailure.REFUSED else fromSidecarCode(code)

    /**
     * Classify a sidecar `error.code` token (transport.md 2.4). The token is looked up and never
     * copied, so an unknown or hostile value cannot reach the log.
     *
     * Arguments:
     *     code: The token, or null when the failure carried none.
     *
     * Returns:
     *     The failure class; [LinkFailure.SIDECAR_DOWN] for a missing code or an internal fault,
     *     [LinkFailure.OTHER] for a token this build does not know.
     */
    fun fromSidecarCode(code: String?): LinkFailure =
        when (code) {
            null, SidecarErrorCode.INTERNAL -> LinkFailure.SIDECAR_DOWN
            SidecarErrorCode.NOT_PAIRED, SidecarErrorCode.PEER_REVOKED, SidecarErrorCode.PEER_NOT_ALLOWED ->
                LinkFailure.NOT_PAIRED
            SidecarErrorCode.DIAL_TIMEOUT -> LinkFailure.TIMEOUT
            SidecarErrorCode.DIAL_FAILED -> LinkFailure.REFUSED
            SidecarErrorCode.TUNNEL_CLOSED -> LinkFailure.DROPPED
            else -> LinkFailure.OTHER
        }
}
