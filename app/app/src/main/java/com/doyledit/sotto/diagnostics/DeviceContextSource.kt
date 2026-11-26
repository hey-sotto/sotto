// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.PowerManager

/**
 * Reads the phone state that usually explains a link event: the network it is on, whether the
 * screen is on, doze, and battery saver. The Android implementation is [AndroidDeviceContextSource];
 * tests pass a fake.
 */
fun interface DeviceContextSource {
    /** The phone state right now. Cheap and safe to call from a dial path. */
    fun current(): DeviceContext

    companion object {
        /** The state a producer reports when it was built without a real source. */
        val Unknown: DeviceContextSource =
            DeviceContextSource {
                DeviceContext(NetworkKind.OTHER, screenOn = false, dozing = false, batterySaver = false)
            }
    }
}

/** Run a system read, answering [default] when it throws, so recording never changes link behavior. */
@Suppress("TooGenericExceptionCaught")
internal inline fun <T> readOrDefault(
    default: T,
    read: () -> T,
): T =
    try {
        read()
    } catch (_: RuntimeException) {
        default
    }

/**
 * The real [DeviceContextSource] over `ConnectivityManager` and `PowerManager`. A service that
 * is missing or a read that throws degrades to the [DeviceContextSource.Unknown] answer for that
 * field rather than failing the dial it is describing.
 *
 * Arguments:
 *     context: Any context; the application context is kept.
 */
class AndroidDeviceContextSource(
    context: Context,
) : DeviceContextSource {
    private val appContext = context.applicationContext

    override fun current(): DeviceContext {
        val power = appContext.getSystemService(Context.POWER_SERVICE) as? PowerManager
        return DeviceContext(
            network = network(),
            // Binder reads: a misbehaving system server must not turn into a failed dial.
            screenOn = readOrDefault(false) { power?.isInteractive ?: false },
            dozing = readOrDefault(false) { power?.isDeviceIdleMode ?: false },
            batterySaver = readOrDefault(false) { power?.isPowerSaveMode ?: false },
        )
    }

    @Suppress("TooGenericExceptionCaught")
    private fun network(): NetworkKind {
        val manager = appContext.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
        val capabilities =
            try {
                manager?.activeNetwork?.let(manager::getNetworkCapabilities)
            } catch (_: RuntimeException) {
                null
            }
        return when {
            manager == null -> NetworkKind.OTHER
            capabilities == null -> NetworkKind.NONE
            capabilities.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) -> NetworkKind.WIFI
            capabilities.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) -> NetworkKind.CELLULAR
            else -> NetworkKind.OTHER
        }
    }
}
