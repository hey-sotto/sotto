// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import com.doyledit.sotto.tools.control.Risk
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

/** The on-disk copy of the Mac's catalog: it survives a relaunch and a bad copy reads as none. */
class DataStoreToolCatalogCacheTest {
    @get:Rule
    val tmp = TemporaryFolder()

    private val job = SupervisorJob()
    private val scope = CoroutineScope(job + Dispatchers.IO)
    private val file by lazy { File(tmp.newFolder(), DataStoreToolCatalogCache.FILE_NAME) }
    private val dataStore by lazy { PreferenceDataStoreFactory.create(scope = scope) { file } }

    @After
    fun tearDown() = runBlocking { job.cancelAndJoin() }

    private val tools =
        listOf(
            CatalogTool("web_search", "Search the web", "Look it up.", Risk.LOW, "mac", null),
            CatalogTool("send_sms", "Send SMS", "Text someone.", Risk.HIGH, "phone", "sms"),
        )

    @Test
    fun nothingStoredReadsAsNoCatalog() =
        runBlocking {
            assertNull(DataStoreToolCatalogCache(dataStore).read())
        }

    @Test
    fun aWrittenCatalogReadsBackInOrder() =
        runBlocking {
            val cache = DataStoreToolCatalogCache(dataStore)

            cache.write(tools)

            assertEquals(tools, cache.read())
        }

    @Test
    fun aCopyWrittenByAnOlderBuildLoadsWithNoUnavailableReason() =
        runBlocking {
            val old = """{"tools":[{"name":"web_search","display_name":"Search","risk":"low","executor":"mac"}]}"""
            dataStore.edit { it[stringPreferencesKey("catalog")] = old }

            val tool = DataStoreToolCatalogCache(dataStore).read()!!.single()

            assertNull(tool.unavailableReason)
        }

    @Test
    fun anUnavailableReasonRoundTripsThroughTheCache() =
        runBlocking {
            val cache = DataStoreToolCatalogCache(dataStore)
            val unavailable =
                listOf(CatalogTool("web_search", "Search", "", Risk.LOW, "mac", null, "no_search_backend"))

            cache.write(unavailable)

            assertEquals(unavailable, cache.read())
        }

    @Test
    fun anUnreadableCopyReadsAsNoCatalog() =
        runBlocking {
            dataStore.edit { it[stringPreferencesKey("catalog")] = "not json" }

            assertNull(DataStoreToolCatalogCache(dataStore).read())
        }

    @Test
    fun aSourceKeepsTheCacheCurrentAndNamesItsTools() =
        runBlocking {
            val cache = DataStoreToolCatalogCache(dataStore)
            val source = ToolCatalogSource(ToolCatalogClient { tools }, cache)

            source.load()

            val offline = ToolCatalogSource(ToolCatalogClient { error("offline") }, cache)
            assertEquals(setOf("web_search", "send_sms"), offline.cachedNames())
        }

    @Test
    fun refreshCachesTheLiveCatalogAndSwallowsAnOfflineMac() =
        runBlocking {
            val cache = InMemoryToolCatalogCache()

            ToolCatalogSource(ToolCatalogClient { error("offline") }, cache).refresh()
            assertNull(cache.read())

            ToolCatalogSource(ToolCatalogClient { tools }, cache).refresh()
            assertEquals(tools, cache.read())
        }
}
