// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.theme

import androidx.compose.ui.graphics.Color

// SOTTO brand palette, matching the design site (sotto.doyled-it.com): a warm amber
// primary on a near-black canvas, with teal as the "connected / safe" secondary and soft
// lavender for the speech pipeline. Amber leads, teal supports. Coral is reserved for
// sensitive / error states and never co-occurs with amber as the sole distinguishing cue.
val Amber = Color(0xFFFFB454)
val AmberTint = Color(0xFFFFD9A0)
val Teal = Color(0xFF5FD3C4)
val TealBright = Color(0xFF7FE3D6)
val Lavender = Color(0xFFB69CFF)
val Coral = Color(0xFFFF8C6B)

// Warm off-white text and the muted / faint greys, straight from the design site.
val Text = Color(0xFFE9E5D9)
val Muted = Color(0xFF97A0AB)
val Faint = Color(0xFF6C7682)

// Layered near-black surfaces, from the app canvas up to raised cards and bubbles, plus a
// dim neutral outline. Values track the design site's --ink scale and faint hairlines.
val Ink0 = Color(0xFF0B0D10)
val Ink1 = Color(0xFF11151B)
val Ink2 = Color(0xFF161C25)
val Ink3 = Color(0xFF1D2531)
val OutlineDim = Color(0xFF2A323D)
