// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.models

import kotlinx.coroutines.flow.Flow
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

/**
 * The app's view of the mini's model-management surface (issue #226, docs/specs/api.md
 * section 6.1). The picker depends only on this narrow port, not on the transport: the
 * production [TunnelingModelsClient] drives the Mac over the iroh sidecar, and tests (and
 * previews before a Mac is paired) supply a fake.
 *
 * The three operations mirror the REST surface one to one: [catalog] lists what is
 * installed (each model with its verdict), the model in use, the recommended model, and the
 * resident set; [setActive] picks the one model every turn runs on (pinning it resident);
 * and [pull] streams a download's progress so the UI can render it and notify on completion.
 */
interface ModelsClient {
    /**
     * Fetch the installed models, the model in use, the recommended model, and the resident set.
     *
     * @return the current model catalog from `GET /v1/models`.
     */
    suspend fun catalog(): ModelCatalog

    /**
     * Pick the one model every turn runs on, pinning it resident.
     *
     * @param model the backend tag to use. The Mac rejects a blank tag with a `422`.
     * @return the model now in use, echoed by `POST /v1/models/active`.
     */
    suspend fun setActive(model: String): String

    /**
     * Download a model, streaming its progress.
     *
     * @param model the backend tag to pull.
     * @return a cold flow of [PullProgress]; it completes when the download finishes and
     *     fails (throws into the collector) when the transport drops.
     */
    fun pull(model: String): Flow<PullProgress>
}

/**
 * How an installed model compares with the recommended one (`models[].evaluation`).
 *
 * The phone renders [summary] as sent and never rebuilds a verdict sentence; [verdict] only
 * picks the line's tint.
 *
 * @property verdict one of `recommended`, `comparable`, `above`, `weaker`, `not_fit_safety`,
 *     or `not_fit_latency`.
 * @property summary the sentence to show for the verdict, built on the Mac.
 */
@Serializable
data class ModelEvaluation(
    val verdict: String,
    val summary: String,
)

/**
 * One installed model on the mini (`GET /v1/models` `models[]`).
 *
 * @property name the backend tag, for example `gemma4:26b`.
 * @property size the on-disk size in bytes, or null when the backend omits it.
 * @property modifiedAt the backend's last-modified timestamp string, or null.
 * @property evaluation the model's verdict, or null when it has not been evaluated.
 */
@Serializable
data class InstalledModel(
    val name: String,
    val size: Long? = null,
    @SerialName("modified_at") val modifiedAt: String? = null,
    val evaluation: ModelEvaluation? = null,
)

/**
 * One resident model on the mini (`GET /v1/models` `loaded[]`).
 *
 * @property name the backend tag currently held in memory.
 * @property sizeVram the bytes resident, or null when the backend omits it.
 * @property expiresAt when the model unloads (Ollama's `UNTIL`); a pinned model reports a
 *     far-future value, or null when the backend omits it.
 */
@Serializable
data class LoadedModel(
    val name: String,
    @SerialName("size_vram") val sizeVram: Long? = null,
    @SerialName("expires_at") val expiresAt: String? = null,
)

/**
 * The `GET /v1/models` body: the installed set, the model in use, the recommended model,
 * where the full comparison lives, and the resident set.
 *
 * This is Sotto's own management shape, not OpenAI's `{"object": "list", ...}`: it carries
 * the verdicts, the pin, and the residency the picker renders.
 *
 * @property models every installed model, each with its verdict.
 * @property active the model every turn runs on, whether or not it is installed.
 * @property recommended the recommended model's tag, whether or not it is installed.
 * @property evaluationsUrl where the full model comparison is published.
 * @property loaded the currently resident models.
 */
@Serializable
data class ModelCatalog(
    val models: List<InstalledModel> = emptyList(),
    val active: String,
    val recommended: String,
    @SerialName("evaluations_url") val evaluationsUrl: String,
    val loaded: List<LoadedModel> = emptyList(),
)

/**
 * One progress line of a `POST /v1/models/pull` download (newline-delimited JSON).
 *
 * @property status the backend phase string; `success` marks a completed pull and `error`
 *     a failed one (the terminal line the stream ends on).
 * @property total the total bytes to transfer for the current layer, when known.
 * @property completed the bytes transferred so far for the current layer, when known.
 */
@Serializable
data class PullProgress(
    val status: String,
    val total: Long? = null,
    val completed: Long? = null,
)
