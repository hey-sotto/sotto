// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import android.app.Activity
import android.content.Context
import android.content.ContextWrapper
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.Stable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.doyledit.sotto.tools.CallAccess
import com.doyledit.sotto.tools.CallPermissionRequests
import com.doyledit.sotto.tools.Capability
import com.doyledit.sotto.tools.ContactsAccess
import com.doyledit.sotto.tools.ContactsAccessRequests
import com.doyledit.sotto.tools.PermissionRequestSignal
import com.doyledit.sotto.tools.PlaceCallToolExecutor
import com.doyledit.sotto.tools.RecipientResolver
import com.doyledit.sotto.tools.ToolLoop
import com.doyledit.sotto.ui.a11y.announces
import com.doyledit.sotto.ui.tools.BlockedGrantStore

/** A runtime permission asked for at the point of use: its key, its request signal and its words. */
enum class PermissionKind(
    val capability: String,
    val permission: String,
    val requests: PermissionRequestSignal,
    val deniedMessage: (blocked: Boolean) -> String,
) {
    CONTACTS(
        Capability.CONTACTS,
        RecipientResolver.READ_CONTACTS_PERMISSION,
        ContactsAccessRequests,
        ContactsAccess::deniedMessage,
    ),
    CALL(
        Capability.PHONE_CALL,
        PlaceCallToolExecutor.CALL_PHONE_PERMISSION,
        CallPermissionRequests,
        CallAccess::deniedMessage,
    ),
}

/**
 * Asks for a runtime permission at the point of use: contacts for a turn that named a contact the
 * phone could not look up, or `CALL_PHONE` for a call that is ready to be placed. The tool loop
 * raises the [kind]'s request; this shows the system dialog, or, when the system will no longer
 * show it, says so plainly with a way to settings. A denial leaves a banner saying what does not
 * work and how to allow it. Nothing here touches a contact or a number.
 */
@Stable
internal class PermissionPromptState(
    private val device: PermissionDevice,
    private val store: BlockedGrantStore,
    private val kind: PermissionKind = PermissionKind.CONTACTS,
) {
    /** Null when there is nothing to say; otherwise whether only settings can grant it now. */
    var blocked: Boolean? by mutableStateOf(null)
        private set

    internal var launch: () -> Unit = {}
    private var asking = false

    // The grant as of the last look, so a flip made outside the dialog (in settings) is seen once.
    private var lastGranted = device.granted()

    /** Whether the system dialog was launched and is not yet answered. */
    internal val isAsking: Boolean get() = asking

    /** Show the system dialog unless one is already up (two lookups in a turn raise two requests). */
    fun launchOnce() {
        asking = true
        launch()
    }

    /** Re-read the grant when the screen comes back, so a grant made in settings clears the banner. */
    fun onResume() {
        val nowGranted = granted()
        if (nowGranted) {
            // A grant made in settings moves no signal of its own: tell the tool loop it landed.
            if (!lastGranted) device.onAllowed()
            blocked = null
        }
        lastGranted = nowGranted
        if (kind.requests.takePending()) onNeeded()
    }

    private fun granted(): Boolean = device.granted()

    /** Handle a lookup that was refused for want of contacts access. */
    fun onNeeded() {
        kind.requests.takePending()
        when (ContactsAccess.step(granted(), kind.capability in store.load())) {
            ContactsAccess.Step.None -> blocked = null
            ContactsAccess.Step.Ask -> if (!asking) launchOnce()
            ContactsAccess.Step.OpenSettings -> blocked = true
        }
    }

    /** Handle the system dialog's answer. */
    fun onResult(allowed: Boolean) {
        asking = false
        // A request raised while the dialog was up was answered by it.
        kind.requests.takePending()
        if (allowed) {
            lastGranted = true
            blocked = null
            store.save(store.load() - kind.capability)
            device.onAllowed()
            return
        }
        val noDialogLeft = device.noDialogLeft()
        if (noDialogLeft) store.save(store.load() + kind.capability)
        blocked = noDialogLeft
    }

    /**
     * The permission screen the wake popup launches has finished: read where the grant stands now.
     * The screen recorded a "don't ask again" in the store itself, so a refusal here is blocked
     * (settings only) or plain (the dialog may be asked again).
     */
    fun onReturned() {
        asking = false
        kind.requests.takePending()
        blocked = if (granted()) null else kind.capability in store.load()
    }

    /** The banner text, or null when there is nothing to say. */
    fun message(): String? = blocked?.let(kind.deniedMessage)

    fun dismiss() {
        blocked = null
    }

    fun openSettings() = device.openSettings()
}

/** What the prompt needs from the phone: the grant, the system's answer, and the settings page. */
internal interface PermissionDevice {
    /** Whether the permission is held now. */
    fun granted(): Boolean

    /** Whether the system will no longer show its dialog (after a denial). */
    fun noDialogLeft(): Boolean

    /** Tell the tool loop the grant moved. */
    fun onAllowed()

    /** Open the app's system settings page. */
    fun openSettings()
}

internal class AndroidPermissionDevice(
    private val context: Context,
    private val permission: String,
) : PermissionDevice {
    override fun granted() = ContextCompat.checkSelfPermission(context, permission) == PackageManager.PERMISSION_GRANTED

    override fun noDialogLeft(): Boolean {
        val activity = context.findActivity()
        return activity != null && !ActivityCompat.shouldShowRequestPermissionRationale(activity, permission)
    }

    override fun onAllowed() = ToolLoop.getInstance(context.applicationContext).notifyCapabilitiesChanged()

    override fun openSettings() {
        val intent =
            Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", context.packageName, null))
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        runCatching { context.startActivity(intent) }
    }
}

/**
 * The wake popup's view of contacts access. Its session window cannot ask the system, so the
 * popup launches [com.doyledit.sotto.assist.ContactsPermissionActivity] and opens the settings
 * page through the session, both passed in.
 */
internal class PopupPermissionDevice(
    private val context: Context,
    private val permission: String,
    private val settings: () -> Unit,
) : PermissionDevice {
    override fun granted() = ContextCompat.checkSelfPermission(context, permission) == PackageManager.PERMISSION_GRANTED

    // The permission screen records this itself; the popup only reads the store.
    override fun noDialogLeft() = false

    override fun onAllowed() = ToolLoop.getInstance(context.applicationContext).notifyCapabilitiesChanged()

    override fun openSettings() = settings()
}

@Composable
internal fun rememberPermissionPrompt(kind: PermissionKind): PermissionPromptState {
    val context = LocalContext.current
    val state =
        remember(context, kind) {
            PermissionPromptState(
                AndroidPermissionDevice(context, kind.permission),
                BlockedGrantStore.forContext(context.applicationContext),
                kind,
            )
        }
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission(), state::onResult)
    state.launch = { launcher.launch(kind.permission) }
    // Only while the screen is in front: the system dialog cannot be shown from the background.
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { state.onResume() }
    LaunchedEffect(state, lifecycle) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            kind.requests.requests.collect { state.onNeeded() }
        }
    }
    return state
}

/** The banner above the composer after a permission was refused. */
@Composable
internal fun PermissionBanner(state: PermissionPromptState) {
    val blocked = state.blocked ?: return
    val message = state.message() ?: return
    Surface(color = MaterialTheme.colorScheme.surfaceVariant, modifier = Modifier.fillMaxWidth()) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(start = 16.dp, end = 8.dp, top = 4.dp, bottom = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text(text = message, modifier = Modifier.weight(1f).padding(vertical = 8.dp).announces(message))
            TextButton(onClick = { if (blocked) state.openSettings() else state.launchOnce() }) {
                Text(if (blocked) "Open settings" else "Allow")
            }
            TextButton(onClick = state::dismiss) { Text("Dismiss") }
        }
    }
}

private tailrec fun Context.findActivity(): Activity? =
    when (this) {
        is Activity -> this
        is ContextWrapper -> baseContext.findActivity()
        else -> null
    }
