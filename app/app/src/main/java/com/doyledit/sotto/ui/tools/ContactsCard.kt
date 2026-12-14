// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.tools

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.tools.Capability
import com.doyledit.sotto.tools.ContactsAccess
import com.doyledit.sotto.ui.a11y.readsAs

/** Contacts access, shown on its own so it can be allowed before any tool that uses it is on. */
@Composable
internal fun ContactsCard(
    list: ToolsListState,
    onAllow: () -> Unit,
) {
    val on = Capability.CONTACTS in list.granted
    val blocked = Capability.CONTACTS in list.blocked
    val title = "Contacts"
    Text(
        title,
        style = MaterialTheme.typography.labelMedium,
        color = MaterialTheme.colorScheme.primary,
        modifier = Modifier.padding(start = 4.dp, bottom = 6.dp).readsAs(title, heading = true),
    )
    Card(modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(
                if (on) {
                    "Allowed. sotto looks up names for texts and calls on this phone. " +
                        "Numbers never leave it."
                } else {
                    ContactsAccess.deniedMessage(blocked)
                },
                style = MaterialTheme.typography.bodyMedium,
            )
            if (!on) {
                OutlinedButton(onClick = onAllow) { Text(if (blocked) "Open settings" else "Allow contacts") }
            }
        }
    }
}
