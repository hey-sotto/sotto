// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable

// SOTTO is a dark-first product, so the app ships one deliberate deep-teal scheme
// rather than following the system light/dark toggle. Teal is the primary (send
// bubbles, actions), amber and lavender are the warm accents, and layered teal
// surfaces separate the canvas, cards, and received bubbles.
private val SottoColors =
    darkColorScheme(
        primary = Teal,
        onPrimary = DeepTeal,
        primaryContainer = Surface3,
        onPrimaryContainer = Mint,
        inversePrimary = TealBright,
        secondary = Amber,
        onSecondary = DeepTeal,
        secondaryContainer = Surface2,
        onSecondaryContainer = Cloud,
        tertiary = Lavender,
        onTertiary = DeepTeal,
        tertiaryContainer = Surface2,
        onTertiaryContainer = Cloud,
        background = Surface0,
        onBackground = Mint,
        surface = Surface0,
        onSurface = Mint,
        surfaceVariant = Surface2,
        onSurfaceVariant = Slate,
        surfaceContainerLowest = Surface0,
        surfaceContainerLow = Surface1,
        surfaceContainer = Surface1,
        surfaceContainerHigh = Surface2,
        surfaceContainerHighest = Surface3,
        outline = SlateDim,
        outlineVariant = Surface3,
        error = Peach,
        onError = DeepTeal,
    )

/**
 * The app theme: the SOTTO deep-teal palette over Material 3. Dark-only by design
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
