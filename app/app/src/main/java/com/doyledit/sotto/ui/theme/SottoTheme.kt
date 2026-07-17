// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable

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

/**
 * The app theme: the SOTTO near-black palette over Material 3. Dark-only by design
 * (see [SottoColors]).
 */
@Composable
fun SottoTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = SottoColors,
        typography = SottoTypography,
        content = content,
    )
}
