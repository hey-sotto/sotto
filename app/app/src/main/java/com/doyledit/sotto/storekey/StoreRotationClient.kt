// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import com.doyledit.sotto.transport.SidecarDataPlane
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.util.concurrent.atomic.AtomicBoolean

/** What `POST /v1/rotate-key` came back with (api.md 9.3). */
sealed interface RotateResult {
    /** A 200: the Mac re-encrypted its store under the new key and now holds it. */
    data object Rotated : RotateResult

    /** `400 invalid_key`: a key was malformed or the two were equal. Nothing changed. */
    data object InvalidKey : RotateResult

    /** `409 encryption_disabled`: the Mac's store is not encrypted, so there is nothing to rotate. */
    data object EncryptionDisabled : RotateResult

    /** `409 key_mismatch`: the Mac does not hold the old key this phone offered. Nothing changed. */
    data object KeyMismatch : RotateResult

    /** `409 rotation_in_progress`: another rotation is running. Nothing changed by this request. */
    data object RotationInProgress : RotateResult

    /** `503 orchestrator_locked`: the Mac is locked. Nothing changed. */
    data object Locked : RotateResult

    /** `503 busy_retry`: the Mac could not quiesce in time. Nothing changed; try again. */
    data object BusyRetry : RotateResult

    /**
     * `500 rotation_failed`: the Mac rolled back and the old key still works. This is the only
     * 5xx the Mac answers for "nothing changed"; every other 5xx is [Unknown].
     *
     * Arguments:
     *     detail: The Mac's message, which names the failing column. Null when it gave none.
     */
    data class Failed(val detail: String?) : RotateResult

    /** The request never left this phone (no peer, no sidecar), so the Mac cannot have acted. */
    data object NotSent : RotateResult

    /**
     * The request was written but no usable answer came back (a dropped link, a timeout), or the
     * answer was not one the contract calls "nothing changed" (an unknown code, a cut-off body, a
     * 502, any other 4xx or 5xx, a 2xx without `{"status":"rotated"}`). The Mac may or may not
     * have committed, so neither key may be thrown away.
     */
    data object Unknown : RotateResult
}

/** What `POST /v1/rotate-key/confirm` came back with. */
enum class ConfirmResult {
    /** A 200: the Mac holds this key and has deleted its old-key copy (idempotent). */
    Confirmed,

    /** `409 key_mismatch`: the Mac does not hold this key. The copy is untouched. */
    KeyMismatch,

    /** `409 rotation_in_progress`: retry shortly. */
    RotationInProgress,

    /** `503 orchestrator_locked`: the first unlock with the new key deletes the copy instead. */
    Locked,

    /** `500 copy_not_deleted`: the Mac could not remove `<store>.pre-rotation`; the owner must. */
    CopyNotDeleted,

    /** `400 invalid_key`: the Mac cannot read the key, so repeating the request cannot help. */
    InvalidKey,

    /** The Mac answered with a 4xx this phone does not know; repeating it cannot help. */
    Rejected,

    /** No usable answer (transport fault, unpaired) or an unknown 5xx. Retryable. */
    Failed,
}

/** What a non-deleting probe (`POST /v1/rotate-key/confirm` with `probe: true`) came back with. */
enum class ProbeResult {
    /** A 200 `{"status":"verified"}`: the Mac holds this key and opens its canary. Nothing was deleted. */
    Verified,

    /** `409 key_mismatch`: the Mac does not hold this key. */
    KeyMismatch,

    /**
     * Anything else: no answer, a busy or locked Mac, or a 2xx that is not `verified` (a Mac that
     * ignores the flag answers `confirmed` and has already deleted its copy, which proves nothing
     * this phone may act on).
     */
    Unknown,
}

/** Rotates the Mac's store key over the iroh tunnel. */
interface StoreRotationClient {
    /**
     * `POST /v1/rotate-key`. The Mac may take up to about 30 s to drain before it rewrites.
     *
     * Arguments:
     *     oldKeyB64: The key the Mac holds now, standard-alphabet base64.
     *     newKeyB64: The key to seal everything under, standard-alphabet base64.
     */
    suspend fun rotate(
        oldKeyB64: String,
        newKeyB64: String,
    ): RotateResult

    /**
     * `POST /v1/rotate-key/confirm`: the phone promoted and backed up the new key, so the Mac may
     * delete its old-key copy of the database.
     *
     * Arguments:
     *     keyB64: The new key, standard-alphabet base64.
     */
    suspend fun confirm(keyB64: String): ConfirmResult

    /**
     * The same request with `probe: true`: asks whether the Mac holds this key, and never makes it
     * delete its old-key copy. Used to settle a pending key before the new key is backed up.
     *
     * Arguments:
     *     keyB64: The pending key, standard-alphabet base64.
     */
    suspend fun probe(keyB64: String): ProbeResult
}

/**
 * The production [StoreRotationClient], dialed like [TunnelingStoreUnlockClient].
 *
 * The read is bounded by [readTimeoutMs] with a watchdog that closes the connection, since a
 * blocking socket read does not answer to coroutine cancellation. A request that was never
 * written is [RotateResult.NotSent]; one that was written but unanswered is [RotateResult.Unknown].
 *
 * @property connector opens one duplex connection to the local sidecar per call.
 * @property ioDispatcher the dispatcher the blocking socket work runs on.
 * @property json the codec for the control frames and the request body.
 * @property readTimeoutMs how long to wait for the Mac's answer: its drain (30 s) plus the rewrite.
 * @property macPeer reads the currently paired Mac, or null when this phone is unpaired.
 */
class TunnelingStoreRotationClient(
    private val connector: SidecarConnector,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = SidecarDataPlane.DEFAULT_JSON,
    private val readTimeoutMs: Long = DEFAULT_READ_TIMEOUT_MS,
    private val macPeer: () -> MacPeer?,
) : StoreRotationClient {
    private class Reply(val code: Int?, val body: String)

    // What one exchange came to: an answer, a request that never left, or one that left unanswered.
    private sealed interface Attempt {
        data class Answered(val reply: Reply) : Attempt

        data object NotSent : Attempt

        data object Lost : Attempt
    }

    // Thrown out of the exchange when failing before anything was written.
    private class NotSentException(cause: Throwable) : Exception(cause)

    override suspend fun rotate(
        oldKeyB64: String,
        newKeyB64: String,
    ): RotateResult {
        val body = json.encodeToString(RotateBody.serializer(), RotateBody(oldKeyB64, newKeyB64))
        return when (val attempt = attempt(ROTATE_PATH, body)) {
            is Attempt.Answered -> mapRotate(attempt.reply)
            Attempt.NotSent -> RotateResult.NotSent
            Attempt.Lost -> RotateResult.Unknown
        }
    }

    override suspend fun confirm(keyB64: String): ConfirmResult {
        val body = json.encodeToString(ConfirmBody.serializer(), ConfirmBody(keyB64))
        return when (val attempt = attempt(CONFIRM_PATH, body)) {
            is Attempt.Answered -> mapConfirm(attempt.reply)
            Attempt.NotSent, Attempt.Lost -> ConfirmResult.Failed
        }
    }

    override suspend fun probe(keyB64: String): ProbeResult {
        val body = json.encodeToString(ConfirmBody.serializer(), ConfirmBody(keyB64, probe = true))
        return when (val attempt = attempt(CONFIRM_PATH, body)) {
            is Attempt.Answered -> mapProbe(attempt.reply)
            Attempt.NotSent, Attempt.Lost -> ProbeResult.Unknown
        }
    }

    // Every failure but a cancel is a result, never a throw: callers fire this from a screen.
    @Suppress("TooGenericExceptionCaught") // a transport fault of any kind means "no answer"
    private suspend fun attempt(
        path: String,
        body: String,
    ): Attempt {
        val peer = macPeer() ?: return Attempt.NotSent
        return try {
            Attempt.Answered(exchange(peer, path, body))
        } catch (e: CancellationException) {
            throw e
        } catch (_: NotSentException) {
            Attempt.NotSent
        } catch (_: Exception) {
            Attempt.Lost
        }
    }

    @Suppress("TooGenericExceptionCaught") // opening or handshaking failed: nothing was written
    private suspend fun exchange(
        peer: MacPeer,
        path: String,
        body: String,
    ): Reply =
        withContext(ioDispatcher) {
            val connection =
                try {
                    connector.open()
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    throw NotSentException(e)
                }
            coroutineScope {
                // Closes the connection on a timeout and on a cancel alike: a blocking read does not
                // answer to cancellation, and a read left open would hold the delivery lock.
                val finished = AtomicBoolean(false)
                val watchdog =
                    // Undispatched, so the cleanup is armed before the read can start: a watchdog
                    // cancelled before its first run would never close anything.
                    launch(start = CoroutineStart.UNDISPATCHED) {
                        try {
                            delay(readTimeoutMs)
                        } finally {
                            if (!finished.get()) connection.close()
                        }
                    }
                try {
                    connection.use {
                        val reader = connection.input.bufferedReader()
                        val output = connection.output
                        try {
                            SidecarDataPlane(peer, json).handshake(reader, output)
                        } catch (e: CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            throw NotSentException(e)
                        }
                        output.write(SidecarDataPlane.post(path, body).toByteArray())
                        output.flush()
                        val head = readHead(reader)
                        Reply(head?.code, head?.let { readBoundedBody(reader, it.contentLength) }.orEmpty())
                    }
                } finally {
                    finished.set(true)
                    watchdog.cancel()
                }
            }
        }

    private fun errorField(
        body: String,
        field: String,
    ): String? =
        runCatching { json.parseToJsonElement(body).jsonObject["error"]?.jsonObject?.get(field) }
            .getOrNull()
            ?.let { runCatching { it.jsonPrimitive.contentOrNull }.getOrNull() }

    @Suppress("ReturnCount")
    private fun mapRotate(reply: Reply): RotateResult {
        val code = reply.code ?: return RotateResult.Unknown
        // Only the documented body counts as a commit: promotion destroys the old key, and a
        // probe settles anything else at no risk.
        if (code in HTTP_OK_MIN..HTTP_OK_MAX) {
            return if (statusField(reply.body) == "rotated") RotateResult.Rotated else RotateResult.Unknown
        }
        // Discard the pending key only on a (status, code) pair the contract calls "nothing
        // changed". Anything else, a cut-off body or a 502 included, is Unknown: the Mac may have
        // committed before it failed.
        return when (code to errorField(reply.body, "code")) {
            HTTP_BAD_REQUEST to "invalid_key" -> RotateResult.InvalidKey
            HTTP_CONFLICT to "encryption_disabled" -> RotateResult.EncryptionDisabled
            HTTP_CONFLICT to "key_mismatch" -> RotateResult.KeyMismatch
            HTTP_CONFLICT to "rotation_in_progress" -> RotateResult.RotationInProgress
            HTTP_UNAVAILABLE to "orchestrator_locked" -> RotateResult.Locked
            HTTP_UNAVAILABLE to "busy_retry" -> RotateResult.BusyRetry
            HTTP_SERVER_ERROR to "rotation_failed" -> RotateResult.Failed(errorField(reply.body, "message"))
            else -> RotateResult.Unknown
        }
    }

    private fun statusField(body: String): String? =
        runCatching { json.parseToJsonElement(body).jsonObject["status"]?.jsonPrimitive?.contentOrNull }.getOrNull()

    @Suppress("ReturnCount")
    private fun mapConfirm(reply: Reply): ConfirmResult {
        val code = reply.code ?: return ConfirmResult.Failed
        if (code in HTTP_OK_MIN..HTTP_OK_MAX) return ConfirmResult.Confirmed
        return when (code to errorField(reply.body, "code")) {
            HTTP_CONFLICT to "key_mismatch" -> ConfirmResult.KeyMismatch
            HTTP_CONFLICT to "rotation_in_progress" -> ConfirmResult.RotationInProgress
            HTTP_UNAVAILABLE to "orchestrator_locked" -> ConfirmResult.Locked
            HTTP_SERVER_ERROR to "copy_not_deleted" -> ConfirmResult.CopyNotDeleted
            HTTP_BAD_REQUEST to "invalid_key" -> ConfirmResult.InvalidKey
            else -> if (code in HTTP_CLIENT_MIN..HTTP_CLIENT_MAX) ConfirmResult.Rejected else ConfirmResult.Failed
        }
    }

    @Suppress("ReturnCount")
    private fun mapProbe(reply: Reply): ProbeResult {
        val code = reply.code ?: return ProbeResult.Unknown
        if (code in HTTP_OK_MIN..HTTP_OK_MAX) {
            return if (statusField(reply.body) == "verified") ProbeResult.Verified else ProbeResult.Unknown
        }
        return if (code == HTTP_CONFLICT && errorField(reply.body, "code") == "key_mismatch") {
            ProbeResult.KeyMismatch
        } else {
            ProbeResult.Unknown
        }
    }

    companion object {
        /** The Mac drains for up to 30 s before it rewrites, so the read waits a little over twice that. */
        const val DEFAULT_READ_TIMEOUT_MS = 65_000L
        private const val ROTATE_PATH = "/v1/rotate-key"
        private const val CONFIRM_PATH = "/v1/rotate-key/confirm"
        private const val HTTP_OK_MIN = 200
        private const val HTTP_OK_MAX = 299
        private const val HTTP_BAD_REQUEST = 400
        private const val HTTP_CONFLICT = 409
        private const val HTTP_UNAVAILABLE = 503
        private const val HTTP_SERVER_ERROR = 500
        private const val HTTP_CLIENT_MIN = 400
        private const val HTTP_CLIENT_MAX = 499
    }
}

@Serializable
private data class RotateBody(
    @kotlinx.serialization.SerialName("old_key") val oldKey: String,
    @kotlinx.serialization.SerialName("new_key") val newKey: String,
) {
    // The keys must never reach a log through a data class toString.
    override fun toString(): String = "RotateBody(<redacted>)"
}

@Serializable
private data class ConfirmBody(val key: String, val probe: Boolean = false) {
    override fun toString(): String = "ConfirmBody(<redacted>)"
}
