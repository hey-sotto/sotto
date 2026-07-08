// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.sp
import com.doyledit.sotto.ui.theme.HankenGrotesk
import com.mikepenz.markdown.compose.components.markdownComponents
import com.mikepenz.markdown.compose.elements.MarkdownHighlightedCodeBlock
import com.mikepenz.markdown.compose.elements.MarkdownHighlightedCodeFence
import com.mikepenz.markdown.m3.Markdown
import com.mikepenz.markdown.m3.markdownColor
import com.mikepenz.markdown.m3.markdownTypography
import com.mikepenz.markdown.model.markdownAnimations
import com.mikepenz.markdown.model.rememberMarkdownState
import dev.snipme.highlights.Highlights
import dev.snipme.highlights.model.SyntaxThemes

/**
 * Render an assistant reply as GitHub-flavoured markdown (headings, tables, task lists,
 * lists, block quotes, links, bold, italic) full width. Headings stay close to the body
 * size in the app's Hanken sans, inline code is body-sized and brand-tinted, and code
 * blocks are syntax highlighted with a header carrying the language label and a copy
 * button. Everything scales with the pinch-to-zoom [LocalChatTextScale]; images are not
 * loaded. Parsed with retained state so streaming tokens do not flash a loading state.
 */
@Composable
fun MarkdownText(
    text: String,
    modifier: Modifier = Modifier,
) {
    val scale = LocalChatTextScale.current
    val cs = MaterialTheme.colorScheme
    val highlights = remember { Highlights.Builder().theme(SyntaxThemes.atom(darkMode = true)) }
    val state = rememberMarkdownState(content = text, retainState = true)
    val body = hanken(16.sp, scale, FontWeight.Normal)
    Markdown(
        markdownState = state,
        colors =
            markdownColor(
                text = cs.onSurface,
                codeBackground = cs.surfaceContainerHighest,
                inlineCodeBackground = cs.surfaceContainerHighest,
            ),
        typography =
            markdownTypography(
                text = body,
                paragraph = body,
                ordered = body,
                bullet = body,
                list = body,
                h1 = hanken(23.sp, scale, FontWeight.Bold),
                h2 = hanken(20.sp, scale, FontWeight.Bold),
                h3 = hanken(17.sp, scale, FontWeight.SemiBold),
                h4 = hanken(16.sp, scale, FontWeight.SemiBold),
                h5 = hanken(16.sp, scale, FontWeight.SemiBold),
                h6 = hanken(16.sp, scale, FontWeight.SemiBold),
                quote = body.copy(fontStyle = FontStyle.Italic, color = cs.onSurfaceVariant),
                code =
                    TextStyle(
                        fontFamily = FontFamily.Monospace,
                        color = cs.primary,
                        fontSize = 14.sp * scale,
                        lineHeight = 20.sp * scale,
                    ),
            ),
        components =
            markdownComponents(
                codeFence = {
                    MarkdownHighlightedCodeFence(
                        content = it.content,
                        node = it.node,
                        highlightsBuilder = highlights,
                        showHeader = true,
                    )
                },
                codeBlock = {
                    MarkdownHighlightedCodeBlock(
                        content = it.content,
                        node = it.node,
                        highlightsBuilder = highlights,
                        showHeader = true,
                    )
                },
            ),
        animations = markdownAnimations(animateTextSize = { this }),
        modifier = modifier,
    )
}

/** A Hanken text style at [size] (scaled by the pinch zoom) and [weight], roomy line height. */
private fun hanken(
    size: TextUnit,
    scale: Float,
    weight: FontWeight,
): TextStyle =
    TextStyle(
        fontFamily = HankenGrotesk,
        fontWeight = weight,
        fontSize = size * scale,
        lineHeight = size * 1.4f * scale,
    )
