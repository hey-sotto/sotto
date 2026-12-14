// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** When the transcript follows a streaming reply and when it lets the reader be. */
class ChatScrollFollowTest {
    @Test
    fun atTheBottomIsFollowing() {
        assertTrue(ChatScrollFollow.followsAfterUserScroll(gapPx = 0, thresholdPx = 48))
    }

    @Test
    fun withinTheThresholdIsStillFollowing() {
        assertTrue(ChatScrollFollow.followsAfterUserScroll(gapPx = 48, thresholdPx = 48))
    }

    @Test
    fun pastTheThresholdStopsFollowing() {
        assertFalse(ChatScrollFollow.followsAfterUserScroll(gapPx = 49, thresholdPx = 48))
    }

    @Test
    fun aNewUserMessageAlwaysFollowsAgain() {
        assertTrue(ChatScrollFollow.followsAfterMessagesChanged(2, 3, lastIsUser = true, following = false))
    }

    @Test
    fun aReplyArrivingKeepsAReaderWhoScrolledUpWhereTheyAre() {
        assertFalse(ChatScrollFollow.followsAfterMessagesChanged(3, 4, lastIsUser = false, following = false))
    }

    @Test
    fun aReplyArrivingKeepsFollowingWhenAlreadyFollowing() {
        assertTrue(ChatScrollFollow.followsAfterMessagesChanged(3, 4, lastIsUser = false, following = true))
    }

    @Test
    fun anotherChatLoadingStartsAtTheBottom() {
        assertTrue(ChatScrollFollow.followsAfterMessagesChanged(0, 9, lastIsUser = false, following = false))
        assertTrue(ChatScrollFollow.followsAfterMessagesChanged(9, 4, lastIsUser = false, following = false))
    }

    @Test
    fun theGapIsZeroWhenTheLastItemEndsAtTheViewportEnd() {
        assertEquals(0, ChatScrollFollow.gap(lastIndex = 4, lastVisibleIndex = 4, lastItemEnd = 900, viewportEnd = 900))
    }

    @Test
    fun theGapIsTheHiddenPartOfTheLastItem() {
        assertEquals(
            120,
            ChatScrollFollow.gap(
                lastIndex = 4,
                lastVisibleIndex = 4,
                lastItemEnd = 1020,
                viewportEnd = 900,
            ),
        )
    }

    @Test
    fun aLastItemShortOfTheViewportEndHasNoGapToClose() {
        assertEquals(0, ChatScrollFollow.gap(lastIndex = 4, lastVisibleIndex = 4, lastItemEnd = 700, viewportEnd = 900))
    }

    @Test
    fun anOffscreenLastItemIsFarFromTheBottom() {
        assertEquals(
            Int.MAX_VALUE,
            ChatScrollFollow.gap(
                lastIndex = 9,
                lastVisibleIndex = 6,
                lastItemEnd = 0,
                viewportEnd = 900,
            ),
        )
    }
}
