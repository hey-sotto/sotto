// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import android.util.Log
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/**
 * Wraps a session listener so each drained session also refreshes the cached tool catalog.
 *
 * The erase records an off for every cached catalog tool, so the cache has to be current
 * without the user having opened the Tools screen. The refresh dials the Mac, which can take
 * seconds, so it runs in [scope] and the drain hook returns at once: the first push must not
 * wait on it. A failed refresh is dropped, since it only means the cache stays as it was.
 *
 * Arguments:
 *     delegate: The listener that does the real work.
 *     scope: Where the refresh runs; outlives the session, since the refresh is short.
 *     refresh: Fetches the catalog and stores it.
 */
class CatalogRefreshingListener(
    private val delegate: SyncSessionListener,
    private val scope: CoroutineScope,
    private val refresh: suspend () -> Unit,
) : SyncSessionListener {
    override suspend fun onRemote(change: SyncChange) = delegate.onRemote(change)

    override suspend fun afterDrain() {
        // Start the refresh before the delegate's drain work, which may itself be slow.
        scope.launch {
            try {
                refresh()
            } catch (failure: CancellationException) {
                throw failure
            } catch (
                @Suppress("TooGenericExceptionCaught") failure: Exception,
            ) {
                // android.util.Log is absent on a plain JVM; never let logging fail the refresh.
                runCatching { Log.w(TAG, "catalog refresh failed; the cache is unchanged", failure) }
            }
        }
        delegate.afterDrain()
    }

    private companion object {
        const val TAG = "CatalogRefresh"
    }
}
