// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.outbox

import com.doyledit.sotto.storekey.KeyWrapper
import com.doyledit.sotto.storekey.writeAtomically
import java.io.File

/** Where the outbox keeps its queue between process lives. */
interface LocalTurnStore {
    /** The saved queue, or an empty one when none exists or it cannot be opened. */
    fun load(): OutboxSnapshot

    /** Replace the saved queue with [snapshot]. */
    fun save(snapshot: OutboxSnapshot)

    /** Delete the saved queue. */
    fun clear()
}

/**
 * A [LocalTurnStore] that seals the queue into one app-private file via [wrapper]. The queue holds
 * what the owner said, so it is sealed at rest like the voiceprint (a Keystore KEK wraps an AES-GCM
 * blob), never written as plaintext. A blob that cannot be opened reads as empty: the cost is a
 * few unreported exchanges, never a crash. The write is atomic (temp then rename).
 *
 * Arguments:
 *     file: The blob's path in app-private storage.
 *     wrapper: Seals and opens the blob.
 */
class WrappedFileLocalTurnStore(
    private val file: File,
    private val wrapper: KeyWrapper,
) : LocalTurnStore {
    override fun load(): OutboxSnapshot {
        if (!file.exists()) return OutboxSnapshot()
        return runCatching {
            OutboxJson.decodeFromString(OutboxSnapshot.serializer(), wrapper.unwrap(file.readBytes()).decodeToString())
        }.getOrDefault(OutboxSnapshot())
    }

    override fun save(snapshot: OutboxSnapshot) {
        val sealed = wrapper.wrap(OutboxJson.encodeToString(OutboxSnapshot.serializer(), snapshot).encodeToByteArray())
        writeAtomically(file, TEMP_PREFIX, sealed)
    }

    override fun clear() {
        file.delete()
    }

    companion object {
        /** The sealed queue's file name, public so the erase path deletes it. */
        const val FILE_NAME = "local-turns.enc"
        private const val TEMP_PREFIX = "local-turns"
    }
}
