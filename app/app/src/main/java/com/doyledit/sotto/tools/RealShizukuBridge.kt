// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import android.content.pm.PackageManager
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import rikka.shizuku.Shizuku

/**
 * The binder-backed [ShizukuBridge]: the concrete implementation that talks to the real
 * Shizuku service (docs/specs/tools.md section 6.2). It observes the Shizuku binder liveness
 * and this app's permission, and drives the explicit grant request.
 *
 * A process singleton (see [getInstance]) because Shizuku's listeners are registered against
 * its static API, so registering them once avoids duplicate callbacks across ViewModel
 * recreations. The unit-tested seam is [ShizukuBridge]; this class only runs on a device with
 * Shizuku installed, so it carries no tests of its own and is exercised on-device.
 */
class RealShizukuBridge private constructor() : ShizukuBridge {
    private val _binderStatus = MutableStateFlow(readStatus())
    override val binderStatus: StateFlow<ShizukuBinderStatus> = _binderStatus.asStateFlow()

    // Set for the duration of one in-flight requestPermission call; completed by the result
    // listener. Only one request is outstanding at a time (the UI drives them serially).
    @Volatile
    private var pending: CompletableDeferred<Boolean>? = null

    private val onBinderReceived = Shizuku.OnBinderReceivedListener { refresh() }
    private val onBinderDead = Shizuku.OnBinderDeadListener { _binderStatus.value = ShizukuBinderStatus.Absent }
    private val onPermissionResult =
        Shizuku.OnRequestPermissionResultListener { requestCode, grantResult ->
            if (requestCode == REQUEST_CODE) {
                val granted = grantResult == PackageManager.PERMISSION_GRANTED
                pending?.complete(granted)
                pending = null
                refresh()
            }
        }

    init {
        Shizuku.addBinderReceivedListenerSticky(onBinderReceived)
        Shizuku.addBinderDeadListener(onBinderDead)
        Shizuku.addRequestPermissionResultListener(onPermissionResult)
    }

    override suspend fun requestPermission(): Boolean {
        // A prompt is only possible on v11+ with a live binder and a missing grant. In every
        // other case report the current grant: pre-v11 used a runtime-permission model with no
        // in-app prompt path, and a live grant needs no request.
        if (!binderAlive() || hasPermission() || Shizuku.isPreV11()) return hasPermission()
        val deferred = CompletableDeferred<Boolean>()
        pending = deferred
        Shizuku.requestPermission(REQUEST_CODE)
        val granted = deferred.await()
        refresh()
        return granted
    }

    /**
     * Re-read the binder and permission live and publish the derived status. Called before a
     * gate decision so an external change (the user revoking the grant in the Shizuku app,
     * which fires no callback here) is seen, rather than acting on a stale cached grant.
     */
    fun refresh() {
        _binderStatus.value = readStatus()
    }

    private fun readStatus(): ShizukuBinderStatus =
        if (!binderAlive()) ShizukuBinderStatus.Absent else ShizukuBinderStatus.Alive(hasPermission())

    private fun binderAlive(): Boolean = Shizuku.pingBinder()

    private fun hasPermission(): Boolean =
        runCatching { Shizuku.checkSelfPermission() == PackageManager.PERMISSION_GRANTED }.getOrDefault(false)

    companion object {
        /** The request code correlating the permission prompt to its result. */
        private const val REQUEST_CODE = 4711

        @Volatile
        private var instance: RealShizukuBridge? = null

        /** The process-wide bridge, created and its listeners registered on first use. */
        fun getInstance(): RealShizukuBridge =
            instance ?: synchronized(this) {
                instance ?: RealShizukuBridge().also { instance = it }
            }
    }
}
