// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.settings

import kotlin.math.abs

/** The smallest transcript text scale, the floor for both the pinch gesture and settings. */
const val MIN_TEXT_SCALE = 0.7f

/** The largest transcript text scale, the ceiling for both the pinch gesture and settings. */
const val MAX_TEXT_SCALE = 2.4f

/**
 * How dark the canvas is.
 *
 * Sotto is a dark-first product: the identity is amber on near-black and the app deliberately
 * does not follow the system light/dark toggle (CLAUDE.md, Branding). So the theme choice is
 * how deep the black goes, not whether the app is dark, and the amber / teal / coral palette is
 * identical in both.
 */
enum class ThemeMode(
    /** The label shown on the settings chip. */
    val label: String,
) {
    /** The design-site canvas, `#0B0D10`: layered near-blacks that keep cards readable. */
    NEAR_BLACK("Near black"),

    /** True `#000000`, which an OLED panel renders as unlit pixels. */
    TRUE_BLACK("True black"),
}

/**
 * A text size offered on the settings screen. The transcript's pinch-to-zoom sets any value
 * between [MIN_TEXT_SCALE] and [MAX_TEXT_SCALE], so these are the named stops on that same
 * continuous scale rather than a second, competing setting.
 */
enum class TextSizeOption(
    /** The label shown on the settings chip. */
    val label: String,
    /** The multiplier applied to message type. */
    val scale: Float,
) {
    SMALL("Small", 0.85f),
    DEFAULT("Default", 1.0f),
    LARGE("Large", 1.25f),
    LARGEST("Largest", 1.5f),
    ;

    companion object {
        /**
         * The offered size closest to [scale], so a pinched transcript still shows one chip as
         * selected however the user got there.
         *
         * Arguments:
         *     scale: Any text scale in the zoom range.
         */
        fun nearest(scale: Float): TextSizeOption = entries.minBy { abs(it.scale - scale) }
    }
}

/**
 * The app-wide preferences the settings screen owns (issue #299): how dark the canvas is, how
 * large message text is, and which relay the link falls back to.
 *
 * The voice defaults are not here: they are [com.doyledit.sotto.voice.VoicePreferences], shared
 * with the in-conversation voice sheet so the two surfaces edit one value.
 *
 * Arguments:
 *     theme: The canvas darkness (see [ThemeMode]).
 *     textScale: The transcript text multiplier, clamped to the zoom range.
 *     relayUrl: The relay to prefer over the one the Mac advertised at pairing, or null to use
 *         the paired Mac's own relay (docs/specs/config-and-secrets.md section 9: app and Mac
 *         should agree on the relay, or both use defaults).
 */
data class AppPreferences(
    val theme: ThemeMode = ThemeMode.NEAR_BLACK,
    val textScale: Float = 1f,
    val relayUrl: String? = null,
) {
    /** The offered text size this scale reads as, for the settings chips. */
    val textSize: TextSizeOption get() = TextSizeOption.nearest(textScale)
}
