// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import android.content.Context
import com.doyledit.sotto.settings.AppPreferencesStore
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
    private val relayOverride: () -> String? = { null },
) {
    /**
     * The paired Mac, or null if this phone has not paired yet.
     *
     * The relay the settings screen pins wins over the one the Mac advertised in its ticket
     * (docs/specs/config-and-secrets.md section 9: the two sides should agree on the relay).
     * Applying it here means every dial path picks it up, since they all read the peer through
     * this store. It is only a hint either way: the NodeId is what authorizes the connection.
     */
    fun load(): MacPeer? {
        if (!file.exists()) return null
        val peer = runCatching { json.decodeFromString(MacPeer.serializer(), file.readText()) }.getOrNull()
        val override = relayOverride()
        return if (override == null) peer else peer?.copy(relayUrl = override)
    }

    /** Persist the paired Mac, replacing any earlier pairing. */
    fun save(peer: MacPeer) {
        file.writeText(json.encodeToString(MacPeer.serializer(), peer))
    }

    companion object {
        /** The pairing file under the app's files dir, deleted by the settings unpair. */
        const val FILE_NAME: String = "mac-peer.json"

        /** The store rooted at the app's private files dir, honoring the settings relay override. */
        fun forContext(context: Context): MacPeerStore {
            // The override lambda outlives the call, and callers pass an Activity: hold the
            // application context so a store kept by a ViewModel cannot leak a rotated Activity.
            val app = context.applicationContext
            return MacPeerStore(
                file = File(app.filesDir, FILE_NAME),
                relayOverride = { AppPreferencesStore.forContext(app).state.value.relayUrl },
            )
        }
    }
}
