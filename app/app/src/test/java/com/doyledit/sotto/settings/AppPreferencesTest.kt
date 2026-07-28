// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.settings

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The settings-screen preference model (issue #299): the offered text sizes and how a
 * continuously pinched transcript scale maps back onto them.
 */
class AppPreferencesTest {
    @Test
    fun theOfferedTextSizesAreOrderedAndInsideTheZoomRange() {
        val scales = TextSizeOption.entries.map { it.scale }

        assertEquals(scales.sorted(), scales)
        assertTrue(scales.all { it in MIN_TEXT_SCALE..MAX_TEXT_SCALE })
    }

    @Test
    fun theDefaultTextSizeIsUnscaled() {
        assertEquals(1f, TextSizeOption.DEFAULT.scale, 0f)
        assertEquals(1f, AppPreferences().textScale, 0f)
    }

    @Test
    fun aPinchedScaleShowsAsTheNearestOfferedSize() {
        // The transcript pinch sets any value in the range, so the settings chips have to
        // render some option as selected however the user got there.
        assertEquals(TextSizeOption.DEFAULT, TextSizeOption.nearest(1.02f))
        assertEquals(TextSizeOption.SMALL, TextSizeOption.nearest(MIN_TEXT_SCALE))
        assertEquals(TextSizeOption.LARGEST, TextSizeOption.nearest(MAX_TEXT_SCALE))
    }
}
