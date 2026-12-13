// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp

/**
 * A step's detail as plain text, one line per row. A line that holds an http or https link is
 * underlined and tapping it opens the first link in the browser; every such line is at least
 * 48dp tall. Nothing else is ever linked, and the text is never logged.
 */
@Composable
internal fun ActivityDetail(detail: String) {
    val context = LocalContext.current
    Column(modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp)) {
        detail.lines().filter { it.isNotBlank() }.forEach { line ->
            val links = urlsIn(line)
            if (links.isEmpty()) {
                Text(
                    text = line,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            } else {
                val first = line.substring(links.first())
                Box(
                    modifier =
                        Modifier
                            .fillMaxWidth()
                            .heightIn(min = 48.dp)
                            .clickable(role = Role.Button) { openLink(context, first) },
                    contentAlignment = Alignment.CenterStart,
                ) {
                    Text(
                        text = linked(line, links, MaterialTheme.colorScheme.primary),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
    }
}

private fun linked(
    line: String,
    links: List<IntRange>,
    color: Color,
) = buildAnnotatedString {
    var at = 0
    links.forEach { range ->
        append(line.substring(at, range.first))
        withStyle(SpanStyle(color = color, textDecoration = TextDecoration.Underline)) {
            append(line.substring(range))
        }
        at = range.last + 1
    }
    append(line.substring(at))
}

/** Opens [url] (already known to be http or https) in the browser; a missing handler is ignored. */
private fun openLink(
    context: Context,
    url: String,
) {
    val view = Intent(Intent.ACTION_VIEW, Uri.parse(url))
    runCatching { context.startActivity(view.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
}
