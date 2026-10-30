// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.models

import kotlinx.coroutines.channels.BufferOverflow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.asSharedFlow

/**
 * Receives the model the Mac reports it served a reply with.
 *
 * The conversation reports through this seam so a test can record the reports without the
 * process-wide [ServedModels] bus.
 */
fun interface ServedModelSink {
    /**
     * Report that the Mac answered a turn with [model].
     *
     * @param model the served model tag, as the reply's `model` field named it.
     */
    fun report(model: String)
}

/**
 * The process-wide bus of served-model reports. Each Mac reply names the model that
 * answered it, and the model picker folds that into the badge, so the badge follows the
 * model that actually answered rather than the last tap.
 *
 * Reports are not deduplicated: a repeat of the same tag still corrects a badge that a
 * switch moved since the last report. The buffer keeps only the newest report when the
 * collector falls behind, since only the latest answer matters. The phone's own on-device
 * model never reports here, so a local answer never changes the Mac badge.
 */
object ServedModels : ServedModelSink {
    private val flow =
        MutableSharedFlow<String>(extraBufferCapacity = 1, onBufferOverflow = BufferOverflow.DROP_OLDEST)

    /** The reports, newest last. A subscriber sees only reports made after it subscribed. */
    val reports: SharedFlow<String> = flow.asSharedFlow()

    override fun report(model: String) {
        flow.tryEmit(model)
    }
}
