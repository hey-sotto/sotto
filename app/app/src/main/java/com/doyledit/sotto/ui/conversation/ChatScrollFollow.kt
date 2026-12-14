// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

/** The pure decisions behind a transcript that follows a streaming reply. */
internal object ChatScrollFollow {
    /** How close to the bottom, in dp, still counts as being at the bottom. */
    const val THRESHOLD_DP: Int = 48

    /** Whether the transcript follows after the reader's own scroll, [gapPx] short of the bottom. */
    fun followsAfterUserScroll(
        gapPx: Int,
        thresholdPx: Int,
    ): Boolean = gapPx <= thresholdPx

    /**
     * Whether the transcript follows after the message list changed from [previousSize] to
     * [size]. Sending always follows; so does a different chat loading (the list emptied or
     * shrank). A reply appearing leaves a reader who scrolled up where they are.
     */
    fun followsAfterMessagesChanged(
        previousSize: Int,
        size: Int,
        lastIsUser: Boolean,
        following: Boolean,
    ): Boolean = lastIsUser || previousSize == 0 || size < previousSize || following

    /**
     * How many pixels of the last item hide below the viewport end: 0 when it ends at or above
     * it, [Int.MAX_VALUE] when it is not on screen at all.
     */
    fun gap(
        lastIndex: Int,
        lastVisibleIndex: Int,
        lastItemEnd: Int,
        viewportEnd: Int,
    ): Int =
        when {
            lastVisibleIndex < lastIndex -> Int.MAX_VALUE
            else -> (lastItemEnd - viewportEnd).coerceAtLeast(0)
        }
}
