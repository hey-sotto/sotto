// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.first

/**
 * The phone's copy of the last catalog the Mac sent, so the Tools screen still lists every tool
 * when the Mac is out of reach, and so an erase knows which tools to record off.
 */
interface ToolCatalogCache {
    /** The cached catalog, or null when none was ever stored or the stored copy is unreadable. */
    suspend fun read(): List<CatalogTool>?

    /**
     * Replace the cached catalog.
     *
     * Arguments:
     *     tools: The catalog as the Mac last sent it.
     */
    suspend fun write(tools: List<CatalogTool>)
}

/**
 * A [ToolCatalogCache] in a Preferences DataStore, holding the catalog as the same JSON the
 * Mac sends. The catalog is the same public registry on every Mac and holds nothing about the
 * owner, so a settings erase leaves it in place (the erase reads it to record offs).
 *
 * Arguments:
 *     dataStore: The Preferences DataStore holding the catalog.
 */
class DataStoreToolCatalogCache(
    private val dataStore: DataStore<Preferences>,
) : ToolCatalogCache {
    override suspend fun read(): List<CatalogTool>? {
        val raw = dataStore.data.first()[CATALOG] ?: return null
        // A copy this build cannot read is the same as no copy: the next fetch replaces it.
        return runCatching { ToolCatalogCodec.decode(raw) }.getOrNull()
    }

    override suspend fun write(tools: List<CatalogTool>) {
        val encoded = ToolCatalogCodec.encode(tools)
        dataStore.edit { prefs -> prefs[CATALOG] = encoded }
    }

    companion object {
        /** The DataStore file under the app's files dir. */
        const val FILE_NAME: String = "tool_catalog.preferences_pb"

        private val CATALOG = stringPreferencesKey("catalog")
    }
}

/**
 * What the Tools screen lists and where it came from.
 *
 * Arguments:
 *     tools: The catalog, in registry order.
 *     fromCache: True when the Mac could not be reached and this is the last copy it sent.
 */
data class LoadedCatalog(
    val tools: List<CatalogTool>,
    val fromCache: Boolean,
)

/**
 * Reads the catalog from the Mac and keeps [cache] current, falling back to the cached copy
 * when the Mac cannot be reached. With neither a live nor a cached catalog it rethrows the
 * live failure, so the screen can say why it has nothing to list.
 *
 * Arguments:
 *     client: The live catalog read.
 *     cache: The last catalog the Mac sent.
 */
class ToolCatalogSource(
    private val client: ToolCatalogClient,
    private val cache: ToolCatalogCache,
) {
    /**
     * Load the catalog, preferring the Mac's.
     *
     * Returns:
     *     The live catalog (now cached) or, when the Mac is unreachable, the cached one.
     *
     * Throws:
     *     The live failure, when there is no cached catalog to fall back to.
     */
    suspend fun load(): LoadedCatalog {
        val live = runCatching { client.catalog() }
        live.getOrNull()?.let { tools ->
            // A cache write that fails must not hide a catalog we already have.
            runCatching { cache.write(tools) }.exceptionOrNull()?.rethrowIfCancelled()
            return LoadedCatalog(tools, fromCache = false)
        }
        val failure = live.exceptionOrNull() ?: error("unreachable")
        failure.rethrowIfCancelled()
        val cached = runCatching { cache.read() }.getOrNull()
        if (cached.isNullOrEmpty()) throw failure
        return LoadedCatalog(cached, fromCache = true)
    }

    /**
     * Fetch the catalog and cache it, best effort: an unreachable or unpaired Mac is not an
     * error here. Run once per sync session so the cache (which the erase reads) is current
     * without the user opening the Tools screen.
     */
    suspend fun refresh() {
        val live = runCatching { client.catalog() }
        live.exceptionOrNull()?.rethrowIfCancelled()
        val tools = live.getOrNull() ?: return
        runCatching { cache.write(tools) }.exceptionOrNull()?.rethrowIfCancelled()
    }

    /** The tool names in the cached catalog, empty when there is none. */
    suspend fun cachedNames(): Set<String> {
        val cached = runCatching { cache.read() }.getOrNull().orEmpty()
        return cached.mapTo(mutableSetOf()) { it.name }
    }

    private fun Throwable.rethrowIfCancelled() {
        if (this is CancellationException) throw this
    }
}
