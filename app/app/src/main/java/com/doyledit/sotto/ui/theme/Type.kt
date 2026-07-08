// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.theme

import androidx.compose.material3.Typography
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.sp

// The brand type system: Hanken Grotesk for UI and body text, Fraunces (a display serif)
// for the wordmark and the large greeting. Headings are a touch heavier and calmer than the
// Material baseline, with roomier line height on message and body text. Any style not named
// with an explicit size keeps the Material default sizing but takes the Hanken family.
private val Base = Typography()

private fun style(
    family: FontFamily,
    weight: FontWeight,
    size: TextUnit,
    lineHeight: TextUnit = TextUnit.Unspecified,
    letterSpacing: TextUnit = TextUnit.Unspecified,
) = TextStyle(
    fontFamily = family,
    fontWeight = weight,
    fontStyle = FontStyle.Normal,
    fontSize = size,
    lineHeight = lineHeight,
    letterSpacing = letterSpacing,
)

val SottoTypography =
    Base.copy(
        displayLarge = Base.displayLarge.copy(fontFamily = HankenGrotesk),
        displayMedium = Base.displayMedium.copy(fontFamily = HankenGrotesk),
        displaySmall = Base.displaySmall.copy(fontFamily = HankenGrotesk),
        headlineLarge = Base.headlineLarge.copy(fontFamily = Fraunces, fontWeight = FontWeight.SemiBold),
        headlineMedium = style(Fraunces, FontWeight.SemiBold, 28.sp, lineHeight = 34.sp),
        headlineSmall = style(Fraunces, FontWeight.SemiBold, 24.sp, letterSpacing = 0.5.sp),
        titleLarge = style(HankenGrotesk, FontWeight.SemiBold, 22.sp, letterSpacing = 0.5.sp),
        titleMedium = style(HankenGrotesk, FontWeight.Medium, 17.sp, lineHeight = 24.sp),
        titleSmall = Base.titleSmall.copy(fontFamily = HankenGrotesk),
        bodyLarge = style(HankenGrotesk, FontWeight.Normal, 16.sp, lineHeight = 24.sp),
        bodyMedium = Base.bodyMedium.copy(fontFamily = HankenGrotesk),
        bodySmall = Base.bodySmall.copy(fontFamily = HankenGrotesk),
        labelLarge = style(HankenGrotesk, FontWeight.SemiBold, 15.sp, letterSpacing = 0.3.sp),
        labelMedium = style(HankenGrotesk, FontWeight.SemiBold, 12.sp, letterSpacing = 0.5.sp),
        labelSmall = Base.labelSmall.copy(fontFamily = HankenGrotesk),
    )
