// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

/**
 * The result of transcribing one captured utterance (docs/specs/audio.md section 5.2).
 *
 * Only the fields a minimal client reads are modelled: [text] is the recognized
 * transcript, [language] the detected or requested source language, and
 * [durationSeconds] the decoded audio length. The `segments`, `model`, and `x_sotto`
 * diagnostics from the wire shape are dropped here because the capture path does not
 * need them; a later, richer client can carry them without changing this type's callers.
 */
data class Transcript(
    val text: String,
    val language: String,
    val durationSeconds: Double,
)
