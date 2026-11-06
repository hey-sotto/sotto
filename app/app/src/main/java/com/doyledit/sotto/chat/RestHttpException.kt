// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

/**
 * A non-2xx answer from the Mac's REST API, carrying what its error envelope said
 * (docs/specs/data-and-rest.md 4.10: `{"error": {"message", "type", "param", "code"}}`), so a
 * caller can tell the contract's own refusals from a route this Mac does not have, and a Mac
 * that answered from one that could not be reached (which never throws this type).
 *
 * The exception's own message is the plain sentence the app shows; the envelope's message
 * ([detail], such as "unknown project: <id>") is kept apart, since it names ids, not things a
 * person reads.
 *
 * @property status the HTTP status the Mac answered with.
 * @property errorCode the envelope's `code`, or null when there is none.
 * @property param the envelope's `param`, or null when there is none.
 * @property detail the envelope's `message`, or null when there is none.
 */
class RestHttpException(
    val status: Int,
    val errorCode: String?,
    val param: String?,
    val detail: String?,
    message: String = "your Mac answered HTTP $status",
) : IllegalStateException(message) {
    /** Whether the Mac answered 404, for any reason (an unknown id, or a route it lacks). */
    val isNotFound: Boolean
        get() = status == HTTP_NOT_FOUND

    /**
     * Whether this is the contract's 404 for an unknown project (4.10 to 4.13): the project was
     * deleted since it was listed. It keys on the envelope's `code`, never its `type`: an older
     * Mac answers a route it does not have with its own envelope, `type` `not_found` but `code`
     * null, which is a missing route, not a missing project. A 404 for an unknown note (`param`
     * `note_id`) is not one either.
     */
    val isUnknownProject: Boolean
        get() =
            isNotFound &&
                errorCode == "not_found" &&
                (param == "project_id" || detail.orEmpty().startsWith("unknown project"))

    internal companion object {
        private const val HTTP_NOT_FOUND = 404

        private val lenient = Json { ignoreUnknownKeys = true }

        /**
         * Build the exception for a refused request from its status and body.
         *
         * Arguments:
         *     status: The HTTP status.
         *     body: The response body, which may or may not be an error envelope.
         *     what: What the request was, for the message when the body says nothing.
         */
        fun from(
            status: Int,
            body: String,
            what: String,
        ): RestHttpException {
            val error = runCatching { lenient.decodeFromString(Envelope.serializer(), body).error }.getOrNull()
            return RestHttpException(
                status = status,
                errorCode = error?.code,
                param = error?.param,
                detail = error?.message,
                message = "the Mac rejected $what (HTTP $status)",
            )
        }
    }
}

/**
 * This response when the Mac accepted the request. A refusal throws a [RestHttpException]
 * carrying its status and error envelope. A reply with no status line at all (the tunnel closed
 * before the Mac answered) throws a plain [IllegalStateException] instead: the Mac said nothing,
 * so it is a Mac that could not be reached, never one that refused.
 *
 * Arguments:
 *     what: What the request was, named in the failure message ("the chat delete").
 */
internal fun SidecarResponse.requireOk(what: String): SidecarResponse {
    check(answered) { "your Mac did not answer $what" }
    if (!ok) throw RestHttpException.from(code, body, what)
    return this
}

@Serializable
private data class Envelope(val error: EnvelopeError? = null)

@Serializable
private data class EnvelopeError(
    val message: String? = null,
    val param: String? = null,
    val code: String? = null,
)
