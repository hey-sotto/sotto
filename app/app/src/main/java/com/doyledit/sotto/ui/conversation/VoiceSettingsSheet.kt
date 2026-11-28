// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.voice.PACE_OPTIONS
import com.doyledit.sotto.voice.VOICE_OPTIONS
import com.doyledit.sotto.voice.VoiceInputMode
import com.doyledit.sotto.voice.VoicePreferences

/**
 * The voice-mode settings, shown in a bottom sheet from the gear (modelled on the Claude
 * app's voice settings): the speaking voice, the pace, and the input mode. Each change is
 * reported through [onChange] so the caller can persist it and apply it live.
 */
@Composable
fun VoiceSettingsSheet(
    preferences: VoicePreferences,
    onChange: (VoicePreferences) -> Unit,
    onPreviewVoice: (Int) -> Unit,
) {
    Column(modifier = Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 8.dp)) {
        Text("Voice settings", style = MaterialTheme.typography.titleLarge)
        VoicePreferencesForm(preferences, onChange, onPreviewVoice)
    }
}

/**
 * The voice controls themselves, without the sheet's chrome. Shared by the in-conversation
 * sheet and the voice-defaults section of settings, so both edit one set of preferences rather
 * than offering two views of the same thing.
 *
 * Arguments:
 *     preferences: The voice preferences to render.
 *     onChange: Called with the edited preferences; the caller persists them.
 *     onPreviewVoice: Speaks a sample in the chosen voice. Defaults to doing nothing, for a
 *         caller with no speech pipeline running (settings, outside a voice turn).
 */
@Composable
fun VoicePreferencesForm(
    preferences: VoicePreferences,
    onChange: (VoicePreferences) -> Unit,
    onPreviewVoice: (Int) -> Unit = {},
) {
    Column(modifier = Modifier.fillMaxWidth()) {
        SectionLabel("Voice")
        Row(
            modifier = Modifier.horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            for (voice in VOICE_OPTIONS) {
                FilterChip(
                    selected = voice.speakerId == preferences.speakerId,
                    onClick = {
                        onChange(preferences.copy(speakerId = voice.speakerId))
                        onPreviewVoice(voice.speakerId)
                    },
                    label = { Text(voice.label) },
                )
            }
        }
        SectionLabel("Pace")
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            for (pace in PACE_OPTIONS) {
                FilterChip(
                    selected = pace.speed == preferences.speed,
                    onClick = { onChange(preferences.copy(speed = pace.speed)) },
                    label = { Text(pace.label) },
                )
            }
        }
        SectionLabel("Mode")
        ModeRow(
            title = "Hands free",
            subtitle = "Best for quiet environments",
            selected = preferences.mode == VoiceInputMode.HANDS_FREE,
            onClick = { onChange(preferences.copy(mode = VoiceInputMode.HANDS_FREE)) },
        )
        ModeRow(
            title = "Push to talk",
            subtitle = "Hold to speak, release to send",
            selected = preferences.mode == VoiceInputMode.PUSH_TO_TALK,
            onClick = { onChange(preferences.copy(mode = VoiceInputMode.PUSH_TO_TALK)) },
        )
        SectionLabel("Wake word")
        SwitchRow(
            title = "“Hey Sotto”",
            subtitle = "Listens on-device in the background. The mic stays open, and Android shows the mic indicator.",
            checked = preferences.wakeWord,
            onCheckedChange = { onChange(preferences.copy(wakeWord = it)) },
        )
        SectionLabel("Quick commands")
        SwitchRow(
            title = "Quick commands on this phone",
            subtitle =
                "Timers, alarms, the flashlight, battery, media keys and the time are answered here, " +
                    "even offline. Turn off to send everything to your Mac.",
            checked = preferences.quickCommands,
            onCheckedChange = { onChange(preferences.copy(quickCommands = it)) },
        )
    }
}

@Composable
private fun SectionLabel(text: String) {
    Text(
        text = text.uppercase(),
        style = MaterialTheme.typography.labelMedium,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = Modifier.padding(top = 20.dp, bottom = 8.dp),
    )
}

/** A settings row toggled by a switch, for a setting that is on or off rather than chosen. */
@Composable
private fun SwitchRow(
    title: String,
    subtitle: String,
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit,
) {
    Row(
        modifier =
            Modifier
                .fillMaxWidth()
                .toggleable(value = checked, onValueChange = onCheckedChange)
                .padding(vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(title, style = MaterialTheme.typography.bodyLarge)
            Text(
                subtitle,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Switch(checked = checked, onCheckedChange = null, modifier = Modifier.padding(start = 12.dp))
    }
}

@Composable
private fun ModeRow(
    title: String,
    subtitle: String,
    selected: Boolean,
    onClick: () -> Unit,
) {
    Row(
        modifier =
            Modifier
                .fillMaxWidth()
                .selectable(selected = selected, onClick = onClick)
                .padding(vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(title, style = MaterialTheme.typography.bodyLarge)
            Text(
                subtitle,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        if (selected) {
            Icon(
                Icons.Filled.Check,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.primary,
            )
        }
    }
}
