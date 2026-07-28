// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Link
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.transport.MacPeerStore

/**
 * The settings screen: shows the Mac this phone is linked to and the entry point to
 * pair a new one. Reflects the paired Mac once pairing has run, or the bring-up
 * default until then.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SettingsScreen(
    onBack: () -> Unit,
    onPair: () -> Unit,
    modifier: Modifier = Modifier,
) {
    Scaffold(
        modifier = modifier,
        topBar = {
            TopAppBar(
                title = { Text("Settings") },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                    }
                },
            )
        },
    ) { innerPadding ->
        val context = LocalContext.current
        val peer = remember { MacPeerStore.forContext(context).load() }
        val paired = peer != null
        Column(
            modifier =
                Modifier
                    .padding(innerPadding)
                    .verticalScroll(rememberScrollState())
                    .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            Text("Your Mac", style = MaterialTheme.typography.titleMedium)
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(
                    modifier = Modifier.padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    LabeledValue("Status", if (paired) "Paired" else "Not paired yet")
                    // Unpaired there is no Mac to name: dial trust comes only from pairing
                    // (docs/specs/transport.md section 5), so nothing is shown as if it were one.
                    LabeledValue("Node ID", peer?.nodeId ?: "None yet")
                    LabeledValue(
                        "Address",
                        peer?.directAddresses?.takeIf { it.isNotEmpty() }?.joinToString(", ")
                            ?: "Discovered at pairing",
                    )
                }
            }
            Button(onClick = onPair, modifier = Modifier.fillMaxWidth()) {
                Icon(Icons.Filled.Link, contentDescription = null)
                Text(if (paired) "  Re-pair" else "  Pair a device")
            }
            AssistantRoleCard(modifier = Modifier.fillMaxWidth())
        }
    }
}

@Composable
private fun LabeledValue(
    label: String,
    value: String,
) {
    Text(label, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.primary)
    Text(
        value,
        style = MaterialTheme.typography.bodyMedium,
        maxLines = 2,
        overflow = TextOverflow.Ellipsis,
    )
}
