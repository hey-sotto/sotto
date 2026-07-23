// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import com.doyledit.sotto.settings.ThemeMode

// SOTTO is a dark-first product, so the app ships one deliberate near-black scheme rather
// than following the system light/dark toggle. Amber is the primary (send bubbles, primary
// actions), teal is the "connected / safe" secondary, lavender the tertiary (speech), and
// layered near-black surfaces separate the canvas, cards, and received bubbles.
private val SottoColors =
    darkColorScheme(
        primary = Amber,
        onPrimary = Ink0,
        primaryContainer = Ink3,
        onPrimaryContainer = AmberTint,
        inversePrimary = AmberTint,
        secondary = Teal,
        onSecondary = Ink0,
        secondaryContainer = Ink2,
        onSecondaryContainer = Text,
        tertiary = Lavender,
        onTertiary = Ink0,
        tertiaryContainer = Ink2,
        onTertiaryContainer = Text,
        background = Ink0,
        onBackground = Text,
        surface = Ink0,
        onSurface = Text,
        surfaceVariant = Ink2,
        onSurfaceVariant = Muted,
        surfaceContainerLowest = Ink0,
        surfaceContainerLow = Ink1,
        surfaceContainer = Ink1,
        surfaceContainerHigh = Ink2,
        surfaceContainerHighest = Ink3,
        outline = OutlineDim,
        outlineVariant = Ink3,
        error = Coral,
        onError = Ink0,
    )

// True black for OLED panels, where an unlit pixel costs nothing. Only the canvas and the
// lowest surface drop to pure black: the raised surfaces stay on the near-black ladder, or
// cards, bubbles, and sheets would lose their separation from the background entirely.
private val SottoTrueBlackColors =
    SottoColors.copy(
        background = Color.Black,
        surface = Color.Black,
        surfaceContainerLowest = Color.Black,
    )

/**
 * The app theme: the SOTTO amber-on-near-black palette over Material 3.
 *
 * Dark-only by design (see [SottoColors]); [theme] chooses how deep the black goes, not whether
 * the app is dark, and the amber / teal / coral palette is identical either way.
 *
 * Arguments:
 *     theme: The canvas darkness, from the settings screen.
 *     content: The themed content.
 */
@Composable
fun SottoTheme(
    theme: ThemeMode = ThemeMode.NEAR_BLACK,
    content: @Composable () -> Unit,
) {
    MaterialTheme(
        colorScheme = if (theme == ThemeMode.TRUE_BLACK) SottoTrueBlackColors else SottoColors,
        typography = SottoTypography,
        content = content,
    )
}
