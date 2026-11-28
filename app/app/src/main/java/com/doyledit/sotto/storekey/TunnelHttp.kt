// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import java.io.BufferedReader

// The response-reading half the store-key clients share (unlock and rotation): a status line, the
// headers, and a body read that can never be made to buffer more than a small cap.

private const val CONTENT_LENGTH = "content-length:"

/** The most body characters a store-key client will read, whatever the Mac declares or sends. */
internal const val MAX_BODY_CHARS = 4096

/** A response's status code and declared body length (null when none was declared). */
internal class Head(val code: Int, val contentLength: Int?)

/** Read the status line and the headers, returning the status code and declared length. */
internal fun readHead(reader: BufferedReader): Head? {
    val code = reader.readLine()?.split(" ")?.getOrNull(1)?.toIntOrNull()
    var length: Int? = null
    do {
        val header = reader.readLine()
        if (header != null && header.startsWith(CONTENT_LENGTH, ignoreCase = true)) {
            length = header.substringAfter(':').trim().toIntOrNull()
        }
    } while (!header.isNullOrEmpty())
    return code?.let { Head(it, length) }
}

/**
 * Read at most [MAX_BODY_CHARS] of the body. A declared length is honored so a keep-alive
 * connection is not waited on until it closes; without one, read to the end of the stream.
 */
internal fun readBoundedBody(
    reader: BufferedReader,
    contentLength: Int?,
): String {
    val limit = (contentLength ?: MAX_BODY_CHARS).coerceIn(0, MAX_BODY_CHARS)
    val buffer = CharArray(limit)
    var read = 0
    while (read < limit) {
        val n = reader.read(buffer, read, limit - read)
        if (n < 0) break
        read += n
    }
    return String(buffer, 0, read)
}
