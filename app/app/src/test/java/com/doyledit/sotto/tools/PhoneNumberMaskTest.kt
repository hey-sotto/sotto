// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * Unit tests for [PhoneNumberMask]: the one sanitizer for text that leaves the phone for the Mac.
 */
class PhoneNumberMaskTest {
    @Test
    fun masksPhoneNumberShapedRunsAndNothingElse() {
        val cases =
            listOf(
                "Joe's Pizza 555-0100" to "Joe's Pizza [number]",
                "+1 (415) 555-0123" to "[number]",
                "415.555.0123" to "[number]",
                "no route to +14155550123: no SIM" to "no route to [number]: no SIM",
                "dial +44 20 7946 0958 failed" to "dial [number] failed",
                "(415) 555-0123 and 415-555-0199" to "[number] and [number]",
                "Studio 54" to "Studio 54",
                "Mom (mobile, #2)" to "Mom (mobile, #2)",
                "call 911 now" to "call 911 now",
                "no digits at all" to "no digits at all",
            )
        for ((input, expected) in cases) {
            assertEquals("masking \"$input\"", expected, PhoneNumberMask.mask(input))
        }
    }
}
