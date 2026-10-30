// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.models

/**
 * One model the picker lists, with what the sheet says about it.
 *
 * A row can stand for a model that is not on the mini: the recommended model is always
 * listed (on a fresh mini it is the one to download), and so is the model in use.
 *
 * @property tag the backend tag.
 * @property isRecommended whether this is the recommended model.
 * @property isInstalled whether the model is on the mini.
 * @property inUse whether every turn runs on this model.
 * @property isLoaded whether the model is currently resident on the mini.
 * @property evaluation how the model compares with the recommended one, or null when it has
 *     not been evaluated (always null for a model that is not installed).
 */
data class ModelPickerRow(
    val tag: String,
    val isRecommended: Boolean,
    val isInstalled: Boolean,
    val inUse: Boolean,
    val isLoaded: Boolean,
    val evaluation: ModelEvaluation?,
) {
    /** The row's one-line verdict: the Mac's own sentence when there is one. */
    val verdictLine: String
        get() = if (isInstalled) evaluation?.summary ?: NOT_EVALUATED else NOT_INSTALLED

    private companion object {
        const val NOT_INSTALLED = "Not installed"
        const val NOT_EVALUATED = "Not evaluated"
    }
}

/**
 * The immutable state the model picker renders (issue #226, #418), the MVI shape from
 * CLAUDE.md.
 *
 * @property installed every model installed on the mini.
 * @property activeModel the model every turn runs on, or null until the first catalog read
 *     lands. Sotto runs one model, so there is no routing state to stand in for it.
 * @property recommended the recommended model's tag, or null until the first read.
 * @property evaluationsUrl where the full model comparison is published, or null until the
 *     first read.
 * @property loaded the tags currently resident on the mini.
 * @property switchingTo the tag a switch has been asked for and the Mac has not yet confirmed,
 *     or null. It never moves the in-use mark or the badge; only [activeModel] does.
 * @property isLoading true while the catalog is being fetched.
 * @property error a human-readable message when the last operation failed, else null.
 * @property download the in-flight download's progress, or null when none is running.
 */
data class ModelPickerUiState(
    val installed: List<InstalledModel> = emptyList(),
    val activeModel: String? = null,
    val recommended: String? = null,
    val evaluationsUrl: String? = null,
    val loaded: Set<String> = emptySet(),
    val switchingTo: String? = null,
    val isLoading: Boolean = false,
    val error: String? = null,
    val download: DownloadUiState? = null,
) {
    /** The chip label: the model in use, or [UNKNOWN_LABEL] before the first read lands. */
    val activeLabel: String
        get() = activeModel ?: UNKNOWN_LABEL

    /**
     * One row per model: the recommended model first, whether or not it is installed, then
     * the model in use when it is not installed either, then the other installed models by
     * name.
     *
     * The model in use always has a row. The Mac can name one that is not installed (it was
     * removed, or the configured tag was never pulled), and a picker that dropped it would
     * name a model on the chip that no row accounts for.
     */
    val rows: List<ModelPickerRow>
        get() {
            val byName = installed.associateBy(InstalledModel::name)
            val tags = mutableListOf<String>()
            recommended?.let(tags::add)
            activeModel?.let { if (it !in tags && it !in byName) tags += it }
            tags += installed.map(InstalledModel::name).filter { it !in tags }.sorted()
            return tags.map { tag ->
                val model = byName[tag]
                ModelPickerRow(
                    tag = tag,
                    isRecommended = tag == recommended,
                    isInstalled = model != null,
                    inUse = tag == activeModel,
                    isLoaded = isLoaded(tag),
                    evaluation = model?.evaluation,
                )
            }
        }

    /** Whether [tag] is currently resident on the mini. */
    fun isLoaded(tag: String): Boolean = tag in loaded

    companion object {
        /** What the chip shows before the Mac has said which model it is using. */
        const val UNKNOWN_LABEL = "…"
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
