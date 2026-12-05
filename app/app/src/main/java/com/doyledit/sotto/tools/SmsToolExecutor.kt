// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.telephony.SmsManager
import androidx.core.content.ContextCompat
import com.doyledit.sotto.assist.AssistantRoleController
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.put

/**
 * Reports whether a runtime permission is currently granted (docs/specs/tools.md section
 * 4.1). The on-device implementation checks the app's granted permissions; unit tests supply
 * a fake so the executor's gate is exercised without an Android runtime.
 */
fun interface RuntimePermissionState {
    /** Whether [permission] (an `android.permission.*` string) is granted to the app now. */
    fun isGranted(permission: String): Boolean
}

/**
 * Submits one SMS to the platform (docs/specs/tools.md section 6, `send_sms`). The on-device
 * implementation wraps [SmsManager.sendTextMessage]; unit tests supply a fake seam so the
 * executor's parsing, permission, and error paths run in plain JVM tests. It is a fire-and-
 * submit call: the platform owns delivery, so a return means the message was handed off, not
 * that it was delivered.
 */
fun interface SmsSender {
    /**
     * Send [body] to [destination].
     *
     * Arguments:
     *     destination: Recipient phone number in E.164 form (or a raw address).
     *     body: The plain-text message.
     */
    fun send(
        destination: String,
        body: String,
    )
}

/**
 * The on-device executor for `send_sms`, the first real native phone tool (docs/specs/tools.md
 * section 6). It resolves `to` through the contact book when it is a name ([prepare] does it
 * before the owner is asked to confirm, [execute] again so a direct call is safe), then maps the
 * `{to, body}` arguments onto [SmsSender] and reports a structured
 * [ToolOutcome]: [ToolOutcome.Ok] once the message is handed to the platform,
 * [ToolOutcome.Failed] on malformed arguments or a send error, and [ToolOutcome.Unavailable]
 * when the `SEND_SMS` runtime permission is not granted (which [ToolInvocationHandler] maps to
 * a `status: unavailable` result, dropping the tool to tier two for the rest of the turn).
 *
 * `send_sms` is high-risk, so [ToolInvocationHandler] routes it through per-use confirmation
 * (the phone's local high-risk floor) before it ever reaches this executor; this class runs
 * only after an approval. The permission check here is defense in depth behind the handler's
 * capability gate, so a stale `caps.report` can never turn a missing grant into a silent send.
 *
 * Arguments:
 *     permissions: The runtime-permission source gated on `SEND_SMS`.
 *     sender: The SMS submission seam.
 *     holdsAssistant: Whether Sotto holds the Assistant role right now. Google Play allows
 *         `SEND_SMS` only for the default Assistant handler, so a send is refused (and no card
 *         shown) while it is false, whatever the permission says.
 *     contacts: Resolves a contact name in `to` to a number. The default knows no contacts, so a
 *         name is refused; a number never needs it.
 *     history: Counts each message that was actually sent to a contact, which ranks the names
 *         the speech recognizer is biased toward (issue #450). The default counts nothing.
 */
class SmsToolExecutor(
    private val permissions: RuntimePermissionState,
    private val sender: SmsSender,
    private val holdsAssistant: () -> Boolean,
    contacts: ContactResolver = ContactResolver { emptyList() },
    private val history: ContactHistory = ContactHistory.NONE,
) : DeviceToolExecutor {
    private val recipients = RecipientResolver(contacts, permissions)

    override suspend fun prepare(
        tool: String,
        arguments: JsonElement,
    ): ToolPreparation =
        // A grant revoked since the last caps.report is refused here, before any card is shown.
        if (!holdsAssistant()) {
            ToolPreparation.Unavailable(ASSISTANT_ROLE_REQUIRED)
        } else if (permissions.isGranted(SEND_SMS_PERMISSION)) {
            recipients.prepare(arguments)
        } else {
            ToolPreparation.Unavailable("permission_missing")
        }

    override suspend fun execute(
        tool: String,
        arguments: JsonElement,
    ): ToolOutcome {
        return when {
            !holdsAssistant() -> ToolOutcome.Unavailable(ASSISTANT_ROLE_REQUIRED)
            !permissions.isGranted(SEND_SMS_PERMISSION) -> ToolOutcome.Unavailable("permission_missing")
            else -> parseAndSend(arguments)
        }
    }

    private suspend fun parseAndSend(arguments: JsonElement): ToolOutcome {
        val obj = arguments as? JsonObject ?: return ToolOutcome.Failed("bad_arguments", "expected an object")
        val to = (obj["to"] as? JsonPrimitive)?.contentOrNull?.takeIf(String::isNotBlank)
        val body = (obj["body"] as? JsonPrimitive)?.contentOrNull?.takeIf(String::isNotBlank)
        return when {
            to == null -> ToolOutcome.Failed("bad_arguments", "missing 'to'")
            body == null -> ToolOutcome.Failed("bad_arguments", "missing 'body'")
            else ->
                when (val recipient = recipients.resolve(to)) {
                    is Recipient.Rejected -> recipient.failure
                    is Recipient.Resolved ->
                        trySend(recipient.number, body).also { outcome ->
                            if (outcome is ToolOutcome.Ok) recipients.recordUse(recipient.number, history)
                        }
                }
        }
    }

    private fun trySend(
        to: String,
        body: String,
    ): ToolOutcome =
        runCatching {
            sender.send(to, body)
            ToolOutcome.Ok(buildJsonObject { put("sent", true) })
        }.getOrElse { failure ->
            // A non-Exception Throwable (an Error) or a coroutine cancellation is unrecoverable;
            // propagate it rather than masking it as a Failed result, matching the handler.
            if (failure is CancellationException || failure !is Exception) throw failure
            ToolOutcome.Failed("send_failed", failure.message ?: "The SMS could not be sent.")
        }

    companion object {
        /** The `unavailable` code when Sotto is not the default Assistant, so it may not text. */
        const val ASSISTANT_ROLE_REQUIRED: String = "assistant_role_required"

        /** The runtime permission `send_sms` is backed by (docs/specs/tools.md section 6). */
        const val SEND_SMS_PERMISSION: String = Manifest.permission.SEND_SMS

        /**
         * Build the production executor from a [context], wiring the real permission check and
         * the platform [SmsManager]. Registered under `send_sms` in the tool-loop graph.
         *
         * Arguments:
         *     context: Any context; the application context is retained.
         */
        fun fromContext(context: Context): SmsToolExecutor {
            val app = context.applicationContext
            return SmsToolExecutor(
                permissions = { permission ->
                    ContextCompat.checkSelfPermission(app, permission) == PackageManager.PERMISSION_GRANTED
                },
                sender = PlatformSmsSender(app),
                holdsAssistant = { AssistantRoleController.forContext(app).holdsRole },
                contacts = ContactResolver(ContentResolverContactSource(app)),
                history = ContactHistoryStore.forContext(app),
            )
        }
    }
}

/**
 * The on-device [SmsSender] over [SmsManager]. Splits an over-length message into parts so a
 * long body is not silently truncated, and resolves the manager the modern way on API 31+ and
 * through the deprecated default on older devices (minSdk 26). Not unit-tested (it needs a
 * real telephony stack); the executor's logic is tested through the fake seam.
 */
private class PlatformSmsSender(private val context: Context) : SmsSender {
    override fun send(
        destination: String,
        body: String,
    ) {
        val manager = smsManager()
        val parts = manager.divideMessage(body)
        if (parts.size > 1) {
            manager.sendMultipartTextMessage(destination, null, parts, null, null)
        } else {
            manager.sendTextMessage(destination, null, body, null, null)
        }
    }

    private fun smsManager(): SmsManager =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            context.getSystemService(SmsManager::class.java)
        } else {
            @Suppress("DEPRECATION")
            SmsManager.getDefault()
        }
}
