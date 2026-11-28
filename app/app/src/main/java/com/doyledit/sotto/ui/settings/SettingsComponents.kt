// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Card
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.ui.a11y.readsAs
import com.doyledit.sotto.ui.a11y.sottoHeading

// The small building blocks the settings sections are assembled from: a titled card, a row of
// single-choice chips, a label, a label-and-value pair, and the destructive-action dialog.

/** A titled card holding one settings section. */
@Composable
internal fun SectionCard(
    title: String,
    content: @Composable () -> Unit,
) {
    // A heading, so TalkBack's heading navigation can jump between sections instead of walking
    // every chip and switch on a long settings screen.
    Text(title, style = MaterialTheme.typography.titleMedium, modifier = Modifier.sottoHeading())
    Card(modifier = Modifier.fillMaxWidth()) {
        Column(
            modifier = Modifier.padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            content()
        }
    }
}

/** A row of single-choice chips over an enum's entries. */
@Composable
internal fun <T> ChipRow(
    options: List<T>,
    selected: T,
    label: (T) -> String,
    onSelect: (T) -> Unit,
) {
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        for (option in options) {
            FilterChip(
                selected = option == selected,
                onClick = { onSelect(option) },
                label = { Text(label(option)) },
            )
        }
    }
}

/** A small caps label above a control. */
@Composable
internal fun Label(text: String) {
    Text(
        text.uppercase(),
        style = MaterialTheme.typography.labelMedium,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        // The caps are styling; spoken, an all-caps token is read letter by letter.
        modifier = Modifier.readsAs(text),
    )
}

/** A read-only field: its name in amber over its value. */
@Composable
internal fun LabeledValue(
    label: String,
    value: String,
) {
    // Name and value are one fact, and the value is often an address or an ID that means
    // nothing announced on its own, so they are read together.
    // The nested Column keeps the section card's own 8dp rhythm between the two lines; without
    // it the pair would close up while every other row in the card stayed spaced.
    Column(
        modifier = Modifier.readsAs("$label, $value"),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(label, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.primary)
        Text(
            value,
            style = MaterialTheme.typography.bodyMedium,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

/**
 * The confirmation for a destructive action. Neither unpairing nor erasing can be undone, so
 * each says exactly what it takes and what it leaves behind before it runs.
 *
 * Arguments:
 *     action: The action awaiting confirmation, or null to show nothing.
 *     pendingKey: A key rotation is unsettled, so an erase also drops its pending key.
 *     onConfirm: Run the action.
 *     onDismiss: Back out, changing nothing.
 */
@Composable
internal fun ConfirmDialog(
    action: DestructiveAction?,
    pendingKey: Boolean,
    onConfirm: () -> Unit,
    onDismiss: () -> Unit,
) {
    if (action == null) return
    val (title, body) =
        when (action) {
            DestructiveAction.UNPAIR ->
                "Unpair this Mac?" to
                    "Sotto will stop dialing it and answer on device only until you pair again. " +
                    "Your toggles and preferences are kept."

            DestructiveAction.ERASE -> "Erase local data?" to eraseConfirmBody(pendingKey)
        }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(title) },
        text = { Text(body) },
        confirmButton = {
            TextButton(onClick = onConfirm) {
                Text(
                    if (action == DestructiveAction.UNPAIR) "Unpair" else "Erase",
                    color = MaterialTheme.colorScheme.error,
                )
            }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

/** The erase confirmation's text; [pendingKey] adds [PENDING_KEY_DROPPED]. */
internal fun eraseConfirmBody(pendingKey: Boolean): String =
    "This forgets the Mac, your tool toggles, every preference on this phone, and the key that " +
        "unlocks your Mac's encrypted store. Back that key up first if you have not. It cannot be " +
        "undone." + if (pendingKey) " $PENDING_KEY_DROPPED" else ""

/** Added to the erase confirmation while a key rotation is unsettled. */
internal const val PENDING_KEY_DROPPED =
    "A key rotation has not settled, and your Mac may already use a new key that is lost with the erase."
