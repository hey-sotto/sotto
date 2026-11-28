// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import android.content.Context
import com.doyledit.sotto.transport.LocalSocketConnector
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.transport.SidecarHost
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob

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
                val rotationState = PreferenceRotationStateStore.forContext(app)
                StoreKeyDeliverer(
                    vault = AndroidStoreKeyVault.forContext(app),
                    client =
                        TunnelingStoreUnlockClient(
                            connector = LocalSocketConnector(SidecarHost.socketPath(app)),
                            macPeer = MacPeerStore.forContext(app)::load,
                        ),
                    peerId = { MacPeerStore.forContext(app).load()?.nodeId },
                    // An unresolved rotation settled on this unlock: the new key becomes active, so
                    // the Mac's old-key copy and the owner's backup are both still owed. The unlock
                    // itself already deleted the copy, so only the backup matters in practice.
                    owePromotion = { rotationState.owePromotion(confirm = true) },
                    pendingPeer = { rotationState.pendingPeer },
                ).also { instance = it }
            }
        }
}

/**
 * The process-wide [KeyRotationController], over the same vault and deliverer as
 * [StoreKeyDelivery] so a rotation and a delivery never disagree about the key.
 */
object KeyRotation {
    @Volatile private var instance: KeyRotationController? = null

    // Outlives every screen: the Mac's answer to a rotation must be applied even when the owner
    // has left Settings, and an app is never "done" with a rotation it started.
    private val rotationScope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    /** The one rotation controller for this process. */
    fun forContext(context: Context): KeyRotationController =
        instance ?: synchronized(this) {
            instance ?: context.applicationContext.let { app ->
                val connector = LocalSocketConnector(SidecarHost.socketPath(app))
                val peers = MacPeerStore.forContext(app)
                KeyRotationController(
                    vault = AndroidStoreKeyVault.forContext(app),
                    client = TunnelingStoreRotationClient(connector, macPeer = peers::load),
                    readiness = TunnelingStoreUnlockClient(connector, macPeer = peers::load)::readiness,
                    deliverer = StoreKeyDelivery.forContext(app),
                    state = PreferenceRotationStateStore.forContext(app),
                    paired = { peers.load() != null },
                    peerId = { peers.load()?.nodeId },
                    scope = rotationScope,
                ).also { instance = it }
            }
        }
}
