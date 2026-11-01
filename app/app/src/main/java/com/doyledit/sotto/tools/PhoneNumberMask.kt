// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

/**
 * The one sanitizer for text that leaves the phone for the Mac: contact labels offered back to
 * the model and every failure message in a `tool.result`. The address book never leaves the
 * phone, but a number can still ride out inside text the phone does not write: a display name
 * the owner typed a number into ("Joe's Pizza 555-0100"), or a platform exception that echoes
 * the destination it was handed.
 */
internal object PhoneNumberMask {
    /** What a masked number is replaced with. */
    const val MASK: String = "[number]"

    // Four or more digits, with the separators people type between them (spaces, dots, dashes,
    // parentheses) and an optional leading plus. Three digits ("911") and short runs ("Studio 54")
    // are left alone.
    private val PHONE_SHAPE = Regex("""\+?\(?\d(?:[\s().\-]*\d){3,}""")

    /** Replace each phone-number-shaped run in [text] with [MASK]. */
    fun mask(text: String): String = PHONE_SHAPE.replace(text, MASK)
}
