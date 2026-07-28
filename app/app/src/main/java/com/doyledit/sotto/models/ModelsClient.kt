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
 * installed plus the active pin and the resident set, [setActive] picks and pins a single
 * model (or restores tier routing), and [pull] streams a download's progress so the UI can
 * render it and notify on completion.
 */
interface ModelsClient {
    /**
     * Fetch the installed models, the pinned active model, and the resident set.
     *
     * @return the current model catalog from `GET /v1/models`.
     */
    suspend fun catalog(): ModelCatalog

    /**
     * Pick a single active model (pinning it resident) or restore fast/quality routing.
     *
     * @param model the backend tag to pin as the one active model, or null to restore the
     *     tier routing (the "Auto" choice).
     * @return the active model now in effect, echoed by `POST /v1/models/active`.
     */
    suspend fun setActive(model: String?): String?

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
 * One installed model on the mini (`GET /v1/models` `models[]`).
 *
 * @property name the backend tag, for example `gemma4:26b`.
 * @property size the on-disk size in bytes, or null when the backend omits it.
 * @property modifiedAt the backend's last-modified timestamp string, or null.
 */
@Serializable
data class InstalledModel(
    val name: String,
    val size: Long? = null,
    @SerialName("modified_at") val modifiedAt: String? = null,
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
 * The `GET /v1/models` body: the installed set, the active pin, and the resident set.
 *
 * This is Sotto's own management shape, not OpenAI's `{"object": "list", ...}`: it carries
 * the pin and residency the picker renders.
 *
 * @property models every installed model.
 * @property active the pinned active tag, or null when tier routing is on (the "Auto" state).
 * @property loaded the currently resident models.
 */
@Serializable
data class ModelCatalog(
    val models: List<InstalledModel> = emptyList(),
    val active: String? = null,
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
