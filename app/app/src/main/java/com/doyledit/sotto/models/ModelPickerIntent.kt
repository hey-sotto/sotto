// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.models

/**
 * The intents the model picker can dispatch (issue #226). One `onIntent` entry reduces
 * each into [ModelPickerUiState], the MVI shape from CLAUDE.md.
 */
sealed interface ModelPickerIntent {
    /** Load (or refresh) the installed models, the active pin, and the resident set. */
    data object Load : ModelPickerIntent

    /**
     * Pick a single active model (pinning it resident), or restore tier routing.
     *
     * @property model the tag to pin, or null to restore fast/quality routing ("Auto").
     */
    data class SelectActive(val model: String?) : ModelPickerIntent

    /**
     * Download a model, streaming its progress and notifying on completion.
     *
     * @property model the backend tag to pull.
     */
    data class Download(val model: String) : ModelPickerIntent
}
