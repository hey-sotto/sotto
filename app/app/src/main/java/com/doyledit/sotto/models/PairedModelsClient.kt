// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.models

import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.emitAll
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.withContext

/**
 * A [ModelsClient] that resolves the paired Mac on every call, delegating to a real
 * transport client when one exists and to [UnpairedModelsClient] when none does.
 *
 * The indirection exists because the picker's ViewModel outlives pairing: it is created
 * with the conversation screen, which is the navigation start destination and is never
 * popped, so a client chosen once at construction would stay the unpaired one for the rest
 * of the process even after the user completed the QR + SAS ceremony. Resolving per call
 * keeps the picker correct across a pairing, and keeps the trust-store read off the main
 * thread.
 *
 * @property resolve returns the transport client for the currently paired Mac, or null
 *     when no Mac is paired. Called on [ioDispatcher].
 * @property ioDispatcher the dispatcher the trust-store read runs on.
 */
class PairedModelsClient(
    private val resolve: () -> ModelsClient?,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
) : ModelsClient {
    override suspend fun catalog(): ModelCatalog = withContext(ioDispatcher) { delegate().catalog() }

    override suspend fun setActive(model: String?): String? = withContext(ioDispatcher) { delegate().setActive(model) }

    override fun pull(model: String): Flow<PullProgress> = flow { emitAll(delegate().pull(model)) }.flowOn(ioDispatcher)

    private fun delegate(): ModelsClient = resolve() ?: UnpairedModelsClient
}
