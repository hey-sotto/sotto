// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

private val URL_PATTERN = Regex("""https?://[^\s<>"]+""", RegexOption.IGNORE_CASE)
private const val TRAILING_PUNCTUATION = ".,;:!?)]}'"

/**
 * The ranges of every http and https link in [detail]. Trailing sentence punctuation and an
 * unmatched closing bracket are left out of the link. Other schemes are never linked.
 */
internal fun urlsIn(detail: String): List<IntRange> =
    URL_PATTERN.findAll(detail).mapNotNull { match ->
        var end = match.range.last
        while (end > match.range.first && detail[end] in TRAILING_PUNCTUATION) end--
        // "https://" with nothing after it is not a link.
        end.takeIf { end - match.range.first >= "https://".length }?.let { match.range.first..it }
    }.toList()
