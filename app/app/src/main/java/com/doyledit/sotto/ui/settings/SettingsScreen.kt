// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Link
import androidx.compose.material3.Button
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
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.doyledit.sotto.WakeWordService
import com.doyledit.sotto.settings.TextSizeOption
import com.doyledit.sotto.settings.ThemeMode
import com.doyledit.sotto.ui.conversation.VoicePreferencesForm
import com.doyledit.sotto.voice.VoicePreferences

/**
 * The settings screen: the Mac this phone is linked to, appearance, voice defaults, the relay
 * override, About, and the two destructive actions (issue #299).
 *
 * There is no save button. Every choice is written through as it is made, into the same stores
 * the rest of the app reads, so a text size chosen here is the transcript's size. The relay is
 * the one field with an explicit save, since a half-typed URL must not become the live one.
 *
 * Arguments:
 *     onBack: Leave settings.
 *     onPair: Open the pairing ceremony.
 *     onOpenWakeWord: Open wake-word enrollment (threshold calibration and voice match).
 *     onOpenDiagnostics: Open the diagnostics log screen.
 *     onErased: Called once every local store has been cleared, so the caller can restart the
 *         app at first-run onboarding.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Suppress("LongParameterList") // nav-callback surface; modifier and viewModel are defaulted
@Composable
fun SettingsScreen(
    onBack: () -> Unit,
    onPair: () -> Unit,
    onOpenWakeWord: () -> Unit,
    onOpenDiagnostics: () -> Unit,
    onErased: () -> Unit,
    modifier: Modifier = Modifier,
    viewModel: SettingsViewModel = viewModel(factory = SettingsViewModel.factory(LocalContext.current)),
) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    // Pairing happens on another screen, so the peer is re-read whenever settings comes back.
    LifecycleResumeEffect(viewModel) {
        viewModel.refresh()
        onPauseOrDispose {}
    }
    val context = LocalContext.current
    val keyBackupFiles = rememberKeyBackupFiles(viewModel::onKeyBackup)
    LaunchedEffect(viewModel) {
        viewModel.effects.collect { effect ->
            when (effect) {
                // The wake word is a foreground microphone service, so switching it off here has
                // to stop it, exactly as the in-conversation voice sheet does.
                is SettingsEffect.WakeWordChanged ->
                    if (effect.enabled) WakeWordService.start(context) else WakeWordService.stop(context)

                SettingsEffect.Erased -> onErased()
                is SettingsEffect.KeyBackup -> keyBackupFiles.handle(effect.effect)
            }
        }
    }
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
        Column(
            modifier =
                Modifier
                    .padding(innerPadding)
                    .verticalScroll(rememberScrollState())
                    .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            YourMacSection(state, onPair)
            AppearanceSection(state, viewModel::setTheme, viewModel::setTextSize)
            VoiceDefaultsSection(state, viewModel::setVoice, onOpenWakeWord)
            MacTranscriptionSection(state, viewModel::setMacTranscription, viewModel::acknowledgeMacNotice)
            AssistantRoleCard(modifier = Modifier.fillMaxWidth())
            RelaySection(state, viewModel::onRelayInputChange, viewModel::saveRelay)
            StoreKeySection(state, viewModel)
            DiagnosticsSection(onOpenDiagnostics)
            AboutSection(state)
            DataSection(viewModel::ask, enabled = !state.rotation.destructiveBlocked)
        }
    }
    ConfirmDialog(state.confirming, state.rotation.unresolved, viewModel::confirm, viewModel::dismiss)
    KeyBackupDialog(state.keyBackup.prompt, viewModel::onKeyBackup, state.rotation.backupOwed)
    KeyRotationDialog(state.confirmingRotation, onRotate = viewModel::rotateKey, onCancel = viewModel::dismissRotateKey)
}

@Composable
private fun VoiceDefaultsSection(
    state: SettingsUiState,
    onChange: (VoicePreferences) -> Unit,
    onOpenWakeWord: () -> Unit,
) {
    SectionCard("Voice defaults") {
        VoicePreferencesForm(preferences = state.voice, onChange = onChange)
        // The wake-word status screen: view the calibration, flip voice match, recalibrate
        // (#390). Its own screen since it captures audio and re-arms the service.
        Button(onClick = onOpenWakeWord, modifier = Modifier.fillMaxWidth()) {
            Text("Wake word & voice match")
        }
    }
}

@Composable
private fun YourMacSection(
    state: SettingsUiState,
    onPair: () -> Unit,
) {
    SectionCard("Your Mac") {
        LabeledValue("Status", if (state.paired) "Paired" else "Not paired yet")
        // Unpaired there is no Mac to name: dial trust comes only from pairing
        // (docs/specs/transport.md section 5), so nothing is shown as if it were one.
        LabeledValue("Node ID", state.macNodeId ?: "None yet")
        LabeledValue(
            "Address",
            state.macAddresses.takeIf { it.isNotEmpty() }?.joinToString(", ") ?: "Discovered at pairing",
        )
    }
    Button(onClick = onPair, modifier = Modifier.fillMaxWidth()) {
        Icon(Icons.Filled.Link, contentDescription = null)
        Text(if (state.paired) "  Re-pair" else "  Pair a device")
    }
}

@Composable
private fun AppearanceSection(
    state: SettingsUiState,
    onTheme: (ThemeMode) -> Unit,
    onTextSize: (TextSizeOption) -> Unit,
) {
    SectionCard("Appearance") {
        Label("Theme")
        ChipRow(ThemeMode.entries, state.preferences.theme, { it.label }, onTheme)
        Label("Message text size")
        ChipRow(TextSizeOption.entries, state.textSize, { it.label }, onTextSize)
        Text(
            "Pinching the transcript sets the same size.",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

@Composable
private fun RelaySection(
    state: SettingsUiState,
    onInput: (String) -> Unit,
    onSave: () -> Unit,
) {
    SectionCard("Relay") {
        Text(
            "The link is peer to peer. A relay only forwards ciphertext when the two devices " +
                "cannot punch a direct path, and both sides should name the same one.",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        OutlinedTextField(
            value = state.relayInput,
            onValueChange = onInput,
            modifier = Modifier.fillMaxWidth(),
            singleLine = true,
            label = { Text("Relay URL") },
            placeholder = { Text(state.macRelayUrl ?: "Default relays") },
            isError = state.relayInvalid,
            supportingText = {
                when {
                    state.relayInvalid -> Text("Enter an http or https URL, or leave it blank.")
                    state.relaySaved -> Text("Saved. It applies to the next connection.")
                    else -> Text("Blank uses the relay your Mac advertised at pairing.")
                }
            },
        )
        OutlinedButton(onClick = onSave) { Text("Save relay") }
    }
}

@Composable
private fun AboutSection(state: SettingsUiState) {
    SectionCard("About") {
        LabeledValue("Version", "${state.about.versionName} (${state.about.versionCode})")
        LabeledValue("Package", state.about.packageName)
        LabeledValue("License", state.about.license)
        LabeledValue("Project", "sotto.doyled-it.com")
        val context = LocalContext.current
        OutlinedButton(
            onClick = {
                val view = Intent(Intent.ACTION_VIEW, Uri.parse(state.about.privacyPolicyUrl))
                runCatching { context.startActivity(view.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
            },
            modifier = Modifier.fillMaxWidth(),
        ) { Text("Privacy policy") }
        Text(
            "sotto runs on hardware you own. No third-party service sees your audio, your text, " +
                "or your intent.",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

@Composable
private fun DiagnosticsSection(onOpen: () -> Unit) {
    SectionCard("Diagnostics") {
        Text(
            "A log of link drops, wake near misses and how long each turn took, to explain a " +
                "slow or missed reply. It stays on this phone.",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        OutlinedButton(onClick = onOpen, modifier = Modifier.fillMaxWidth()) { Text("Diagnostics") }
    }
}

@Composable
private fun DataSection(
    onAsk: (DestructiveAction) -> Unit,
    enabled: Boolean,
) {
    SectionCard("Data") {
        Text(
            "Unpairing forgets the Mac and its trust entry. Erasing also clears your tool " +
                "toggles and preferences, returning the app to a fresh install. Neither removes " +
                "anything from the Mac itself.",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            OutlinedButton(onClick = { onAsk(DestructiveAction.UNPAIR) }, enabled = enabled) { Text("Unpair") }
            OutlinedButton(onClick = { onAsk(DestructiveAction.ERASE) }, enabled = enabled) { Text("Erase local data") }
        }
    }
}

@Composable
private fun StoreKeySection(
    state: SettingsUiState,
    viewModel: SettingsViewModel,
) {
    KeyBackupSection(
        state = state.keyBackup,
        onIntent = viewModel::onKeyBackup,
        keyMismatch = state.keyMismatch,
        keyRetry = state.keyRetry,
        onRetryKeyDelivery = viewModel::retryKeyDelivery,
        rotation = state.rotation,
        onRotate = viewModel::askRotateKey,
        onDismissRotationResult = viewModel::dismissRotationResult,
    )
}
