// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.models

import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow

/**
 * The [ModelsClient] used when no Mac is paired: every operation fails, saying so.
 *
 * The models live on the mini, so with no link there is nothing to list, pin, or pull. It
 * fails rather than returning a canned success on purpose: an echoing stub would tick a
 * model as active without anything being pinned, and would post a "download complete"
 * notification for a download that never ran. A visible "pair first" error is the honest
 * state, and the picker renders it.
 */
object UnpairedModelsClient : ModelsClient {
    override suspend fun catalog(): ModelCatalog = unpaired()

    override suspend fun setActive(model: String?): String? = unpaired()

    override fun pull(model: String): Flow<PullProgress> = flow { unpaired() }

    private fun unpaired(): Nothing = error(MESSAGE)

    private const val MESSAGE = "Pair your Mac to manage models."
}
