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
import com.doyledit.sotto.tools.Capability
import com.doyledit.sotto.tools.ContactsAccess
import com.doyledit.sotto.tools.ContactsAccessRequests
import com.doyledit.sotto.tools.RecipientResolver
import com.doyledit.sotto.tools.ToolLoop
import com.doyledit.sotto.ui.a11y.announces
import com.doyledit.sotto.ui.tools.BlockedGrantStore

internal const val CONTACTS = RecipientResolver.READ_CONTACTS_PERMISSION

/**
 * Asks for contacts at the point of use. A turn that named a contact the phone could not look up
 * raises [ContactsAccessRequests]; this shows the system dialog, or, when the system will no
 * longer show it, says so plainly with a way to settings. A denial leaves a banner saying what
 * does not work and how to allow it. Nothing here touches a contact or a number.
 */
@Stable
internal class ContactsAccessPromptState(
    private val device: ContactsAccessDevice,
    private val store: BlockedGrantStore,
) {
    /** Null when there is nothing to say; otherwise whether only settings can grant it now. */
    var blocked: Boolean? by mutableStateOf(null)
        private set

    internal var launch: () -> Unit = {}
    private var asking = false

    /** Whether the system dialog was launched and is not yet answered. */
    internal val isAsking: Boolean get() = asking

    /** Show the system dialog unless one is already up (two lookups in a turn raise two requests). */
    fun launchOnce() {
        asking = true
        launch()
    }

    /** Re-read the grant when the screen comes back, so a grant made in settings clears the banner. */
    fun onResume() {
        if (granted()) blocked = null
        if (ContactsAccessRequests.takePending()) onNeeded()
    }

    private fun granted(): Boolean = device.granted()

    /** Handle a lookup that was refused for want of contacts access. */
    fun onNeeded() {
        ContactsAccessRequests.takePending()
        when (ContactsAccess.step(granted(), Capability.CONTACTS in store.load())) {
            ContactsAccess.Step.None -> blocked = null
            ContactsAccess.Step.Ask -> if (!asking) launchOnce()
            ContactsAccess.Step.OpenSettings -> blocked = true
        }
    }

    /** Handle the system dialog's answer. */
    fun onResult(allowed: Boolean) {
        asking = false
        // A request raised while the dialog was up was answered by it.
        ContactsAccessRequests.takePending()
        if (allowed) {
            blocked = null
            store.save(store.load() - Capability.CONTACTS)
            device.onAllowed()
            return
        }
        val noDialogLeft = device.noDialogLeft()
        if (noDialogLeft) store.save(store.load() + Capability.CONTACTS)
        blocked = noDialogLeft
    }

    /**
     * The permission screen the wake popup launches has finished: read where the grant stands now.
     * The screen recorded a "don't ask again" in the store itself, so a refusal here is blocked
     * (settings only) or plain (the dialog may be asked again).
     */
    fun onReturned() {
        asking = false
        ContactsAccessRequests.takePending()
        blocked = if (granted()) null else Capability.CONTACTS in store.load()
    }

    fun dismiss() {
        blocked = null
    }

    fun openSettings() = device.openSettings()
}

/** What the prompt needs from the phone: the grant, the system's answer, and the settings page. */
internal interface ContactsAccessDevice {
    /** Whether `READ_CONTACTS` is held now. */
    fun granted(): Boolean

    /** Whether the system will no longer show its dialog (after a denial). */
    fun noDialogLeft(): Boolean

    /** Tell the tool loop the grant moved. */
    fun onAllowed()

    /** Open the app's system settings page. */
    fun openSettings()
}

internal class AndroidContactsAccessDevice(private val context: Context) : ContactsAccessDevice {
    override fun granted() = ContextCompat.checkSelfPermission(context, CONTACTS) == PackageManager.PERMISSION_GRANTED

    override fun noDialogLeft(): Boolean {
        val activity = context.findActivity()
        return activity != null && !ActivityCompat.shouldShowRequestPermissionRationale(activity, CONTACTS)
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
internal class PopupContactsAccessDevice(
    private val context: Context,
    private val settings: () -> Unit,
) : ContactsAccessDevice {
    override fun granted() = ContextCompat.checkSelfPermission(context, CONTACTS) == PackageManager.PERMISSION_GRANTED

    // The permission screen records this itself; the popup only reads the store.
    override fun noDialogLeft() = false

    override fun onAllowed() = ToolLoop.getInstance(context.applicationContext).notifyCapabilitiesChanged()

    override fun openSettings() = settings()
}

@Composable
internal fun rememberContactsAccessPrompt(): ContactsAccessPromptState {
    val context = LocalContext.current
    val state =
        remember(context) {
            ContactsAccessPromptState(
                AndroidContactsAccessDevice(context),
                BlockedGrantStore.forContext(context.applicationContext),
            )
        }
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission(), state::onResult)
    state.launch = { launcher.launch(CONTACTS) }
    // Only while the screen is in front: the system dialog cannot be shown from the background.
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { state.onResume() }
    LaunchedEffect(state, lifecycle) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            ContactsAccessRequests.requests.collect { state.onNeeded() }
        }
    }
    return state
}

/** The banner above the composer after contacts access was refused. */
@Composable
internal fun ContactsAccessBanner(state: ContactsAccessPromptState) {
    val blocked = state.blocked ?: return
    val message = ContactsAccess.deniedMessage(blocked)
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
