// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import com.doyledit.sotto.chat.RestHttpException
import com.doyledit.sotto.projects.MacNotPairedException
import com.doyledit.sotto.sync.SyncStreamException
import com.doyledit.sotto.tools.control.ControlStreamException
import kotlinx.coroutines.TimeoutCancellationException
import java.io.IOException
import java.net.ConnectException
import java.net.SocketTimeoutException

/**
 * Turns a thrown error into the closed [LinkFailure] class the log keeps. It reads the exception
 * TYPE and the HTTP status only. The message is never read, so a URL, a node id or a name that an
 * error happens to carry cannot reach the log.
 *
 * A control or sync dial that fails before reaching the Mac throws one type for both "no Mac is
 * paired" and "the sidecar refused", so both map to [LinkFailure.SIDECAR_DOWN].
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
            is ControlStreamException, is SyncStreamException -> LinkFailure.SIDECAR_DOWN to null
            is IOException -> LinkFailure.DROPPED to null
            else -> LinkFailure.OTHER to null
        }
}
