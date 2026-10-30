// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.tools

import androidx.compose.ui.graphics.Color
import com.doyledit.sotto.tools.control.Risk
import com.doyledit.sotto.ui.theme.Amber
import com.doyledit.sotto.ui.theme.Coral
import com.doyledit.sotto.ui.theme.Teal

/**
 * The dot colour of a risk tier (docs/specs/tools.md section 5 and the brand palette): teal for
 * low, amber for medium, coral for high. Coral is for sensitive states only, so it marks the
 * high tier alone. The colour is never the only signal; the tier word is in the group heading
 * and in the row's spoken description.
 */
fun riskColor(risk: Risk): Color =
    when (risk) {
        Risk.LOW -> Teal
        Risk.MEDIUM -> Amber
        Risk.HIGH -> Coral
    }

/** The heading of a risk tier's group. */
fun riskTitle(risk: Risk): String =
    when (risk) {
        Risk.LOW -> "Low risk"
        Risk.MEDIUM -> "Medium risk"
        Risk.HIGH -> "High risk"
    }
