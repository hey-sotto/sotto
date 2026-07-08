// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

/**
 * Dictation controls handed to the composer. Tapping the mic starts capture; the text
 * field is then replaced by a cancel / waveform / confirm row while the live transcript
 * streams in italic above it. [level] is a 0..1 mic amplitude driving the waveform,
 * [partialText] the growing transcript. Confirm places the text in the composer for
 * review and send; cancel discards it.
 */
data class VoiceControls(
    val isListening: Boolean,
    val partialText: String,
    val level: Float,
    val error: String?,
    val onStart: () -> Unit,
    val onConfirm: () -> Unit,
    val onCancel: () -> Unit,
)
