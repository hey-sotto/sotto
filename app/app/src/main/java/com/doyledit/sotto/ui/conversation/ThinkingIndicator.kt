// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.doyledit.sotto.ui.a11y.SpokenText
import com.doyledit.sotto.ui.a11y.announces
import com.doyledit.sotto.ui.theme.Fraunces

/**
 * The "still thinking" placeholder shown before the first token arrives, in place of an
 * empty bubble: a single whimsical word (picked at random per turn) with a bright band of
 * the brand colour sweeping across the letters, like a soft glow. Not in a chat bubble.
 */
@Composable
internal fun ThinkingIndicator(modifier: Modifier = Modifier) {
    val word = remember { THINKING_WORDS.random() }
    val transition = rememberInfiniteTransition(label = "thinking")
    val sweep by transition.animateFloat(
        initialValue = 0f,
        targetValue = 1f,
        animationSpec = infiniteRepeatable(tween(1500, easing = LinearEasing), RepeatMode.Restart),
        label = "sweep",
    )
    // A shimmer in the brand colour: the word sits at a dim teal and a brighter teal gloss
    // sweeps across it, rather than grey text with a separate accent band.
    val dim = MaterialTheme.colorScheme.primary.copy(alpha = 0.45f)
    val bright = MaterialTheme.colorScheme.inversePrimary
    val head = sweep * SWEEP_SPAN
    val brush =
        Brush.linearGradient(
            colors = listOf(dim, dim, bright, dim, dim),
            start = Offset(head - BAND, 0f),
            end = Offset(head, 0f),
        )
    val scale = LocalChatTextScale.current
    Text(
        text = "$word…",
        style =
            MaterialTheme.typography.bodyLarge.copy(
                brush = brush,
                fontFamily = Fraunces,
                fontStyle = FontStyle.Italic,
                fontWeight = FontWeight.Medium,
                fontSize = 21.sp * scale,
                lineHeight = 28.sp * scale,
            ),
        // No horizontal padding: align the word with the reply text's left edge (the list's
        // own content padding provides the inset). The word is chosen at random for whimsy, so
        // a reader hears one stable phrase instead of a different verb every turn, announced
        // because the user is waiting on exactly this state change.
        modifier = modifier.padding(vertical = 4.dp).announces(SpokenText.THINKING),
    )
}

private const val SWEEP_SPAN = 640f
private const val BAND = 260f

/** Whimsical present-participles cycled at random while the model composes a reply. */
private val THINKING_WORDS =
    listOf(
        "Thinking",
        "Pondering",
        "Pontificating",
        "Ruminating",
        "Cogitating",
        "Musing",
        "Percolating",
        "Noodling",
        "Deliberating",
        "Mulling",
        "Conjuring",
        "Brewing",
        "Contemplating",
        "Scheming",
        "Calculating",
        "Reasoning",
        "Wondering",
        "Daydreaming",
        "Brainstorming",
        "Marinating",
        "Synthesizing",
        "Formulating",
        "Deducing",
        "Reflecting",
        "Incubating",
        "Puzzling",
        "Ideating",
        "Meditating",
        "Speculating",
        "Theorizing",
        "Untangling",
        "Deciphering",
        "Concocting",
        "Churning",
        "Simmering",
        "Tinkering",
        "Wrangling",
        "Divining",
        "Chewing on it",
        "Connecting dots",
    )
