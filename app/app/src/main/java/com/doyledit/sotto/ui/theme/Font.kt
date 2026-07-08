// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.theme

import androidx.compose.ui.text.font.Font
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import com.doyledit.sotto.R

// Brand typefaces, matching the design site (sotto.doyled-it.com): Hanken Grotesk for the
// UI and body text, Fraunces (a display serif) for headings and the italic thinking accent.
// Both are Open Font License (see THIRD_PARTY_NOTICES.md). They ship as variable fonts, and
// on API 28+ (the trusted devices are current) the platform interpolates each declared
// weight along the wght axis.

val HankenGrotesk =
    FontFamily(
        Font(R.font.hanken_grotesk, FontWeight.Normal),
        Font(R.font.hanken_grotesk, FontWeight.Medium),
        Font(R.font.hanken_grotesk, FontWeight.SemiBold),
        Font(R.font.hanken_grotesk, FontWeight.Bold),
    )

val Fraunces =
    FontFamily(
        Font(R.font.fraunces, FontWeight.SemiBold),
        Font(R.font.fraunces, FontWeight.Bold),
        Font(R.font.fraunces_italic, FontWeight.Medium, FontStyle.Italic),
        Font(R.font.fraunces_italic, FontWeight.SemiBold, FontStyle.Italic),
    )
