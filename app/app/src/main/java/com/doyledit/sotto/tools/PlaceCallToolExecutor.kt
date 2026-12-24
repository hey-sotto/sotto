// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import androidx.core.content.ContextCompat
import com.doyledit.sotto.tools.ToolArguments.string
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/**
 * Places one phone call to a number (docs/specs/tools.md section 6, `place_call`). The on-device
 * implementation starts an `ACTION_CALL` intent; unit tests supply a fake so the executor's
 * parsing, permission, and error paths run without a telephony stack.
 */
fun interface CallPlacer {
    /**
     * Start a call to [number].
     *
     * Arguments:
     *     number: Recipient phone number in E.164 form (or a raw dialable address).
     */
    fun place(number: String)
}

/**
 * The on-device executor for `place_call` (docs/specs/tools.md section 6). It maps the `{to}`
 * argument onto [CallPlacer] and reports [ToolOutcome.Ok] once the call is started,
 * [ToolOutcome.Failed] on a malformed argument or a placement error, and
 * [ToolOutcome.Unavailable] when the `CALL_PHONE` runtime permission is not granted at execution.
 *
 * `place_call` is high-risk, so [ToolInvocationHandler] routes it through per-use confirmation
 * before it reaches this executor; the permission check here is defense in depth behind the
 * handler's capability gate, so a stale `caps.report` cannot turn a missing grant into a call.
 * Like `send_sms`, a contact name in `{to}` is resolved to a number through the contact book,
 * before the owner is asked to confirm and again here, so an ambiguous name is put back to the
 * model as a question instead of guessed.
 *
 * Arguments:
 *     permissions: The runtime-permission source gated on `CALL_PHONE`.
 *     caller: The call-placement seam.
 *     contacts: Resolves a contact name in `to` to a number. The default knows no contacts, so a
 *         name is refused; a number never needs it.
 *     history: Counts each call that was actually placed to a contact, which ranks the names
 *         the speech recognizer is biased toward (issue #450). The default counts nothing.
 *     onCallPermissionNeeded: Called when a call is ready but `CALL_PHONE` is off, so the app can
 *         ask the owner (see [CallPermissionRequests]). It carries no data.
 */
class PlaceCallToolExecutor(
    private val permissions: RuntimePermissionState,
    private val caller: CallPlacer,
    contacts: ContactResolver = ContactResolver { emptyList() },
    private val history: ContactHistory = ContactHistory.NONE,
    private val onCallPermissionNeeded: () -> Unit = CallPermissionRequests::raise,
) : DeviceToolExecutor {
    private val recipients = RecipientResolver(contacts, permissions)

    override suspend fun prepare(
        tool: String,
        arguments: JsonElement,
    ): ToolPreparation {
        // Resolve first: an ambiguous or unknown name is put back to the model as a question, which
        // needs no permission. The grant is asked for only once the call could really be placed.
        val prepared = recipients.prepare(arguments)
        if (prepared !is ToolPreparation.Ready || permissions.isGranted(CALL_PHONE_PERMISSION)) return prepared
        // No usable `to`: the call is malformed, so say so instead of asking the owner for a grant.
        // Otherwise status error, not unavailable: the tool is not off, the owner is being asked.
        // Neither result carries a name or number.
        val failure =
            if (prepared.recipient == null) {
                ToolOutcome.Failed("bad_arguments", "missing 'to'")
            } else {
                onCallPermissionNeeded()
                ToolOutcome.Failed("permission_missing", PERMISSION_PROMPTED_MESSAGE)
            }
        return ToolPreparation.Rejected(failure)
    }

    override suspend fun execute(
        tool: String,
        arguments: JsonElement,
    ): ToolOutcome {
        val to = ToolArguments.asObject(arguments)?.string("to")
        return when {
            !permissions.isGranted(CALL_PHONE_PERMISSION) -> ToolOutcome.Unavailable("permission_missing")
            to == null -> ToolOutcome.Failed("bad_arguments", "missing 'to'")
            else ->
                when (val recipient = recipients.resolve(to)) {
                    is Recipient.Rejected -> recipient.failure
                    is Recipient.Resolved ->
                        placeCall(recipient.number).also { outcome ->
                            if (outcome is ToolOutcome.Ok) recipients.recordUse(recipient.number, history)
                        }
                }
        }
    }

    private fun placeCall(to: String): ToolOutcome =
        runCatching {
            caller.place(to)
            ToolOutcome.Ok(buildJsonObject { put("placed", true) })
        }.getOrElse { failure ->
            if (failure is CancellationException || failure !is Exception) throw failure
            ToolOutcome.Failed("call_failed", failure.message ?: "The call could not be placed.")
        }

    companion object {
        /** The runtime permission `place_call` is backed by (docs/specs/tools.md section 6). */
        const val CALL_PHONE_PERMISSION: String = Manifest.permission.CALL_PHONE

        /** What the model relays when the call is ready but the permission is off. Names no one. */
        const val PERMISSION_PROMPTED_MESSAGE: String =
            "sotto needs permission to place calls. A prompt is on the phone; allow it, then ask again."

        /**
         * Build the production executor from a [context], wiring the real permission check and an
         * `ACTION_CALL` launcher. Registered under `place_call` in the tool-loop graph.
         *
         * Arguments:
         *     context: Any context; the application context is retained.
         */
        fun fromContext(context: Context): PlaceCallToolExecutor {
            val app = context.applicationContext
            return PlaceCallToolExecutor(
                permissions = { permission ->
                    ContextCompat.checkSelfPermission(app, permission) == PackageManager.PERMISSION_GRANTED
                },
                caller = { number ->
                    val intent =
                        Intent(Intent.ACTION_CALL, Uri.parse("tel:" + Uri.encode(number)))
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    app.startActivity(intent)
                },
                contacts = ContactResolver(ContentResolverContactSource(app)),
                history = ContactHistoryStore.forContext(app),
            )
        }
    }
}
