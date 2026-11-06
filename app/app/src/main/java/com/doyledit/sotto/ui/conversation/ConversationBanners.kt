// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.transport.LinkStatus
import com.doyledit.sotto.ui.a11y.SpokenText
import com.doyledit.sotto.ui.a11y.announces
import com.doyledit.sotto.ui.a11y.decorative

/**
 * An error banner shown above the composer when a turn or a drawer action fails, with Retry when
 * [onRetry] is set and Dismiss when [onDismiss] is set.
 */
@Composable
internal fun ErrorBanner(
    message: String,
    onRetry: (() -> Unit)?,
    onDismiss: (() -> Unit)? = null,
) {
    Surface(
        color = MaterialTheme.colorScheme.errorContainer,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(start = 16.dp, end = 8.dp, top = 4.dp, bottom = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            // The banner appears with the reader's focus somewhere else entirely (the composer
            // it was just sent from), so the failure announces itself rather than waiting to
            // be found. On the text, not the surface: a live region has to be a node that
            // actually has something to say.
            Text(
                text = message,
                modifier = Modifier.weight(1f).padding(vertical = 8.dp).announces(message),
            )
            // A failure with nothing to retry (a chat gone from the Mac) shows no button.
            onRetry?.let { retry -> TextButton(onClick = retry) { Text(text = "Retry") } }
            onDismiss?.let { dismiss -> TextButton(onClick = dismiss) { Text(text = "Dismiss") } }
        }
    }
}

/**
 * A banner shown while the link to the Mac is down.
 *
 * The link source re-probes on its own backoff for as long as this is showing, so the
 * spinner is the honest live indicator that a reconnect is in flight rather than
 * decoration. [onReconnect] short-circuits that backoff for a user who knows the Mac
 * just came back and does not want to wait out the wait.
 */
@Composable
internal fun OfflineBanner(onReconnect: () -> Unit) {
    Surface(
        color = MaterialTheme.colorScheme.surfaceVariant,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(start = 16.dp, end = 8.dp, top = 4.dp, bottom = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            CircularProgressIndicator(
                strokeWidth = 2.dp,
                // The spinner repeats what the sentence beside it already says.
                modifier = Modifier.size(16.dp).decorative(),
            )
            Text(
                text = "Offline. Reconnecting to your Mac.",
                modifier =
                    Modifier
                        .weight(1f)
                        .padding(start = 12.dp, top = 8.dp, bottom = 8.dp)
                        .announces(SpokenText.linkStatus(LinkStatus.Offline)),
            )
            TextButton(onClick = onReconnect) { Text(text = "Try now") }
        }
    }
}
