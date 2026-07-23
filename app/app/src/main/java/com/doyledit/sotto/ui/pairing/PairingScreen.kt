// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.pairing

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.QrCodeScanner
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.doyledit.sotto.ToolLoopService
import com.doyledit.sotto.ui.a11y.SpokenText
import com.doyledit.sotto.ui.a11y.announces
import com.doyledit.sotto.ui.a11y.readsAs

/**
 * The pairing screen: scan the Mac's QR ticket with the camera (or paste it), then
 * confirm the short code shown on both devices matches (docs/specs/transport.md
 * section 4). On confirmation the Mac is trusted and saved as the phone's peer, which
 * is the only way this phone ever gets a Mac to dial.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PairingScreen(
    onBack: () -> Unit,
    onDone: () -> Unit,
    modifier: Modifier = Modifier,
    viewModel: PairingViewModel =
        viewModel(factory = PairingViewModel.factory(LocalContext.current)),
) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    val context = LocalContext.current
    LaunchedEffect(state.phase) {
        // Bring the tool link up the moment pairing succeeds, so it does not wait for the next
        // app launch. start() is idempotent and gated on the pairing this flow just saved.
        if (state.phase == PairingPhase.Paired) ToolLoopService.start(context)
    }
    Scaffold(
        modifier = modifier,
        topBar = {
            TopAppBar(
                title = { Text("Pair with your Mac") },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                    }
                },
            )
        },
    ) { innerPadding ->
        Column(
            modifier =
                Modifier
                    .fillMaxSize()
                    .padding(innerPadding)
                    .padding(24.dp),
            verticalArrangement = Arrangement.spacedBy(20.dp, Alignment.CenterVertically),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            when (state.phase) {
                PairingPhase.EnterTicket -> EnterTicket(state, viewModel)
                PairingPhase.Connecting -> Connecting()
                PairingPhase.Confirming -> Confirm(state, viewModel)
                PairingPhase.Paired -> Paired(onDone)
            }
        }
    }
}

@Composable
private fun EnterTicket(
    state: PairingUiState,
    viewModel: PairingViewModel,
) {
    var scanning by rememberSaveable { mutableStateOf(false) }
    Text(
        if (scanning) {
            "Point the camera at the QR code on your Mac."
        } else {
            "Open pairing on your Mac and scan (or paste) the code it shows."
        },
        style = MaterialTheme.typography.bodyLarge,
        textAlign = TextAlign.Center,
    )
    if (scanning) {
        QrTicketScanner(onTicket = viewModel::onTicketScanned)
    } else {
        OutlinedTextField(
            value = state.ticket,
            onValueChange = viewModel::onTicketChanged,
            label = { Text("Pairing code") },
            modifier = Modifier.fillMaxWidth(),
        )
    }
    state.error?.let {
        Text(
            it,
            color = MaterialTheme.colorScheme.error,
            style = MaterialTheme.typography.bodyMedium,
            // A failed connect leaves the reader's focus on the button that just failed; the
            // reason sits below it and would otherwise have to be hunted for.
            modifier = Modifier.announces(it),
        )
    }
    if (scanning) {
        OutlinedButton(onClick = { scanning = false }, modifier = Modifier.fillMaxWidth()) {
            Text("Enter the code instead")
        }
    } else {
        Button(onClick = { scanning = true }, modifier = Modifier.fillMaxWidth()) {
            Icon(Icons.Filled.QrCodeScanner, contentDescription = null)
            Text("  Scan QR code")
        }
        OutlinedButton(
            onClick = viewModel::connect,
            enabled = state.ticket.isNotBlank(),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text("Connect")
        }
    }
}

@Composable
private fun Connecting() {
    CircularProgressIndicator()
    Text("Connecting to your Mac…", style = MaterialTheme.typography.bodyLarge)
}

@Composable
private fun Confirm(
    state: PairingUiState,
    viewModel: PairingViewModel,
) {
    Text(
        "Does this code match the one on your Mac?",
        style = MaterialTheme.typography.titleMedium,
        textAlign = TextAlign.Center,
    )
    // Read one character at a time, or a screen reader speaks "472916" as a single number and
    // the user has nothing to compare against the digits on the Mac. Mirrors SASFormat there.
    val sas = state.sas.orEmpty()
    Text(
        sas,
        style = MaterialTheme.typography.displayMedium,
        fontSize = 56.sp,
        letterSpacing = 8.sp,
        modifier = Modifier.readsAs(SpokenText.spelledOut(sas)),
    )
    Button(onClick = { viewModel.confirm(matched = true) }, modifier = Modifier.fillMaxWidth()) {
        Text("Yes, they match")
    }
    OutlinedButton(onClick = { viewModel.confirm(matched = false) }, modifier = Modifier.fillMaxWidth()) {
        Text("No, cancel")
    }
}

@Composable
private fun Paired(onBack: () -> Unit) {
    Text("Paired", style = MaterialTheme.typography.headlineMedium)
    Text(
        "This phone is now linked to your Mac.",
        style = MaterialTheme.typography.bodyLarge,
        textAlign = TextAlign.Center,
    )
    Button(onClick = onBack, modifier = Modifier.fillMaxWidth()) {
        Text("Done")
    }
}
