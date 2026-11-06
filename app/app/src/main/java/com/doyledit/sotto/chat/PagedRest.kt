// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import android.util.Log
import kotlinx.serialization.json.Json
import java.net.URLEncoder

/** The JSON codec the REST clients over [SidecarHttpExchange] share: unknown keys ignored. */
internal val RestJson: Json =
    Json {
        ignoreUnknownKeys = true
        encodeDefaults = true
    }

/** One decoded page of a cursor-paged listing (data-and-rest.md 3.4). */
internal data class RestPage<T>(val items: List<T>, val nextCursor: String?)

private const val TAG = "PagedRest"

/**
 * Reads a cursor-paged listing to its end, appending `&cursor=<next_cursor>` (URL-encoded)
 * to [path] for each later page.
 *
 * The cap is a runaway guard, not a limit anyone should reach: if [maxPages] pages are read
 * and the server still offers another, the items read so far are returned and a warning is
 * logged, so a truncated listing is diagnosable.
 *
 * A page the Mac refused throws a [RestHttpException] carrying its status (and error envelope),
 * so a caller tells a refused listing from an unreachable Mac by type, never by message. A page
 * that came back with no status at all is an unreachable Mac ([requireOk]).
 *
 * @param path the request target of the first page, already carrying its query (`?limit=..`).
 * @param what a short noun for the failure and log text, such as "chats".
 * @param maxPages the most pages to read.
 * @param decode turns one response body into its items and next cursor.
 * @return every item read, in page order.
 * @throws RestHttpException when the Mac refused a page.
 */
internal suspend fun <T> SidecarHttpExchange.drainPages(
    path: String,
    what: String,
    maxPages: Int,
    decode: (String) -> RestPage<T>,
): List<T> {
    val items = mutableListOf<T>()
    var cursor: String? = null
    repeat(maxPages) {
        val query = cursor?.let { "&cursor=${URLEncoder.encode(it, Charsets.UTF_8.name())}" }.orEmpty()
        val response = send("GET", path + query, null).requireOk("the $what listing")
        val page = decode(response.body)
        items += page.items
        cursor = page.nextCursor ?: return items
    }
    Log.w(TAG, "listing $what stopped at the $maxPages-page cap; the list is truncated")
    return items
}
