// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import android.content.Context
import com.doyledit.sotto.transport.LocalSocketConnector
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.transport.SidecarHost

/**
 * The process-wide [StoreKeyDeliverer]. The conversation (on connect, and on a locked turn) and
 * Settings (the key-mismatch Retry and a restored key) must share one, so a held key mismatch
 * and the delivery mutex are the same object on both sides.
 */
object StoreKeyDelivery {
    @Volatile private var instance: StoreKeyDeliverer? = null

    /** The one deliverer for this process, built over the paired Mac and the app's vault. */
    fun forContext(context: Context): StoreKeyDeliverer =
        instance ?: synchronized(this) {
            instance ?: context.applicationContext.let { app ->
                StoreKeyDeliverer(
                    vault = AndroidStoreKeyVault.forContext(app),
                    client =
                        TunnelingStoreUnlockClient(
                            connector = LocalSocketConnector(SidecarHost.socketPath(app)),
                            macPeer = MacPeerStore.forContext(app)::load,
                        ),
                    peerId = { MacPeerStore.forContext(app).load()?.nodeId },
                ).also { instance = it }
            }
        }
}
