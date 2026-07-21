// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.models

/**
 * The immutable state the model picker renders (issue #226), the MVI shape from CLAUDE.md.
 *
 * @property installed every model installed on the mini.
 * @property activeModel the pinned active tag, or null when tier routing is on (the "Auto"
 *     choice). A single active model overrides the fast/quality routing for every turn.
 * @property loaded the tags currently resident on the mini.
 * @property isLoading true while the catalog is being fetched.
 * @property error a human-readable message when the last operation failed, else null.
 * @property download the in-flight download's progress, or null when none is running.
 */
data class ModelPickerUiState(
    val installed: List<InstalledModel> = emptyList(),
    val activeModel: String? = null,
    val loaded: Set<String> = emptySet(),
    val isLoading: Boolean = false,
    val error: String? = null,
    val download: DownloadUiState? = null,
) {
    /** The chip label: the active tag, or "Auto" when tier routing is on. */
    val activeLabel: String
        get() = activeModel ?: AUTO_LABEL

    /** Whether [tag] is currently resident on the mini. */
    fun isLoaded(tag: String): Boolean = tag in loaded

    companion object {
        const val AUTO_LABEL = "Auto"
    }
}

/**
 * The progress of one running model download.
 *
 * @property model the backend tag being pulled.
 * @property completed the bytes transferred so far for the current layer.
 * @property total the total bytes to transfer for the current layer, when known.
 * @property status the latest backend phase string, shown while the pull runs.
 */
data class DownloadUiState(
    val model: String,
    val completed: Long = 0,
    val total: Long? = null,
    val status: String = "",
) {
    /** The completed fraction in `0f..1f`, or null when the total is unknown. */
    val fraction: Float?
        get() = total?.takeIf { it > 0 }?.let { (completed.toFloat() / it).coerceIn(0f, 1f) }
}
