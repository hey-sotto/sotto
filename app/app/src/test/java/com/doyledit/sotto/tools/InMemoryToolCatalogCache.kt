// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

/** A [ToolCatalogCache] held in memory, for tests. */
class InMemoryToolCatalogCache(
    private var stored: List<CatalogTool>? = null,
) : ToolCatalogCache {
    override suspend fun read(): List<CatalogTool>? = stored

    override suspend fun write(tools: List<CatalogTool>) {
        stored = tools
    }
}
