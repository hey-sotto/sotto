// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import android.content.Context
import kotlinx.serialization.json.Json
import java.io.File

/**
 * Persists the Mac this phone paired with, so a relaunch keeps the link without
 * re-pairing. Backed by a small JSON file in the app's private dir.
 *
 * There is no fallback peer: dial trust comes only from pairing
 * (docs/specs/transport.md sections 4 and 5), so an unpaired phone has no dial target
 * and [load] reports null until the SAS ceremony saves a real [MacPeer].
 */
class MacPeerStore(
    private val file: File,
    private val json: Json =
        Json {
            ignoreUnknownKeys = true
            prettyPrint = false
        },
) {
    /** The paired Mac, or null if this phone has not paired yet. */
    fun load(): MacPeer? {
        if (!file.exists()) return null
        return runCatching { json.decodeFromString(MacPeer.serializer(), file.readText()) }.getOrNull()
    }

    /** Persist the paired Mac, replacing any earlier pairing. */
    fun save(peer: MacPeer) {
        file.writeText(json.encodeToString(MacPeer.serializer(), peer))
    }

    companion object {
        private const val FILE_NAME = "mac-peer.json"

        /** The store rooted at the app's private files dir. */
        fun forContext(context: Context): MacPeerStore = MacPeerStore(File(context.filesDir, FILE_NAME))
    }
}
