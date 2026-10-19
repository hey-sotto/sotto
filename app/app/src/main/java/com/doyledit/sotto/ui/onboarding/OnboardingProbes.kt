// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.onboarding

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import com.doyledit.sotto.storekey.AndroidStoreKeyVault
import com.doyledit.sotto.tools.RealShizukuBridge
import com.doyledit.sotto.tools.shizukuGrantState
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.voice.VoicePreferencesStore
import java.io.File

// The on-device reads behind the first-run flow: what the phone has been granted, and how the
// Shizuku prompt is raised. Kept apart from OnboardingViewModel so the state machine stays a
// plain JVM class with every OS seam injected.

/**
 * Reads the primed grants off this device. The notification-listener read deliberately checks
 * only the system enablement, not the bound service instance the tool loop needs: onboarding is
 * asking "did you turn it on", and Android binds moments later.
 *
 * Arguments:
 *     context: Any context; the application context is retained.
 */
fun deviceGrantProbe(context: Context): OnboardingGrantProbe {
    val app = context.applicationContext
    return OnboardingGrantProbe {
        // Re-read the binder live: a grant made or revoked in the Shizuku app fires no callback
        // here, so the cached status would be stale exactly when the user has just come back
        // from granting it (the same reason ElevatedActionGate callers refresh first).
        RealShizukuBridge.getInstance().refresh()
        OnboardingGrants(
            microphone = app.isGranted(OnboardingPermissions.MICROPHONE),
            // Enrollment turns the wake word on, so the flow reads the pref to know the optional
            // step is done; it is re-read on resume like the rest, since it changes off-screen.
            wakeWordEnabled = VoicePreferencesStore.forContext(app).state.value.wakeWord,
            // Before Android 13 posting a notification needs no grant, so nothing is outstanding;
            // reporting it held keeps the step (which is not shown there anyway) satisfied.
            notifications =
                Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU ||
                    app.isGranted(Manifest.permission.POST_NOTIFICATIONS),
            notificationListener =
                app.packageName in NotificationManagerCompat.getEnabledListenerPackages(app),
            shizuku = shizukuGrantState(RealShizukuBridge.getInstance().binderStatus.value),
            paired = MacPeerStore.forContext(app).load() != null,
            // The blob's presence, not an unwrap: the question is only whether a key is here.
            storeKey = File(app.filesDir, AndroidStoreKeyVault.BLOB_FILE).exists(),
        )
    }
}

/** The Shizuku prompt, raised through the real bridge. */
fun deviceShizukuGrantRequest(): ShizukuGrantRequest {
    val bridge = RealShizukuBridge.getInstance()
    return ShizukuGrantRequest { bridge.requestPermission() }
}

private fun Context.isGranted(permission: String): Boolean =
    ContextCompat.checkSelfPermission(this, permission) == PackageManager.PERMISSION_GRANTED
