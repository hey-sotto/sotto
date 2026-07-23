// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.settings

import com.doyledit.sotto.transport.TunnelRequest
import java.net.URI
import java.net.URISyntaxException

/**
 * The connection settings the app holds to reach the Mac orchestrator over the iroh
 * link. It is the app-side half of docs/specs/config-and-secrets.md section 9: the
 * pinned Mac node address plus the two transport knobs that must agree with the Mac
 * (the ALPN and the relay). The app never holds a secret here, only the Mac's public
 * [macNodeId] and non-secret transport settings.
 *
 * A `ConnectionSettings` value is always usable: it exists only once the app has pinned
 * a Mac, so "not yet paired" is the absence of a value (a `null` in the repository),
 * never a half-filled instance. Construct one only through [parseConnectionSettings],
 * which validates raw setup input before it can become a value.
 *
 * @property macNodeId the Mac's iroh NodeId, the hex-encoded 32-byte ed25519 public key
 *     the app dials by (docs/specs/transport.md section 2.5).
 * @property alpn the data-plane protocol string both peers must present, defaulting to
 *     [DEFAULT_ALPN].
 * @property relayUrl the agreed relay, or `null` to use the default n0 community relays.
 */
data class ConnectionSettings(
    val macNodeId: String,
    val alpn: String = DEFAULT_ALPN,
    val relayUrl: String? = null,
) {
    companion object {
        /**
         * The data-plane ALPN from docs/specs/transport.md section 10. This is the
         * value used to open a tunnel to the Mac; the pairing ALPN is separate and
         * owned by the pairing flow, not by these steady-state settings.
         */
        const val DEFAULT_ALPN: String = TunnelRequest.DATA_ALPN
    }
}

/**
 * A single reason a set of raw connection settings could not be accepted. One value per
 * field so the setup screen can mark exactly which input to fix.
 */
enum class SettingsError {
    /** No Mac NodeId was entered; the app cannot dial without one. */
    MISSING_MAC_NODE_ID,

    /** The Mac NodeId is not a 64-character hex ed25519 public key. */
    MALFORMED_MAC_NODE_ID,

    /** The ALPN was blank; it must be a non-empty protocol string. */
    BLANK_ALPN,

    /** The relay URL was present but is not an http or https URL. */
    MALFORMED_RELAY_URL,
}

/**
 * The outcome of validating raw connection-setting input: either a usable
 * [ConnectionSettings] or the set of per-field reasons it was rejected.
 */
sealed interface ConnectionSettingsResult {
    /** The input validated into a usable [settings]. */
    data class Valid(val settings: ConnectionSettings) : ConnectionSettingsResult

    /** The input was rejected for the given non-empty set of [errors]. */
    data class Invalid(val errors: Set<SettingsError>) : ConnectionSettingsResult
}

/**
 * The outcome of validating a relay URL on its own, for the settings screen's relay field
 * (issue #299). The relay is the one transport knob a user may reasonably change after pairing,
 * so it validates without needing the rest of a [ConnectionSettings].
 */
sealed interface RelayOverrideResult {
    /**
     * The input was accepted.
     *
     * @property relayUrl the normalized relay, or null when the field was left blank, meaning
     *     fall back to the relay the paired Mac advertised.
     */
    data class Valid(val relayUrl: String?) : RelayOverrideResult

    /** The input was not an http or https URL. */
    data object Invalid : RelayOverrideResult
}

/**
 * Validates a relay URL entered on its own, trimming it and collapsing blank to "no override".
 *
 * @param raw the relay URL as typed.
 * @return the normalized relay, or [RelayOverrideResult.Invalid].
 */
fun parseRelayOverride(raw: String): RelayOverrideResult {
    val trimmed = raw.trim()
    return when {
        trimmed.isEmpty() -> RelayOverrideResult.Valid(null)
        isHttpUrl(trimmed) -> RelayOverrideResult.Valid(trimmed)
        else -> RelayOverrideResult.Invalid
    }
}

private val NODE_ID_PATTERN = Regex("^[0-9a-f]{64}$")

/**
 * Validates raw setup input into a [ConnectionSettings], normalizing as it goes: the
 * NodeId is trimmed and lowercased, the ALPN is trimmed, and a blank relay collapses to
 * `null` (meaning the default n0 relays). Returns [ConnectionSettingsResult.Invalid]
 * with every field's reason when anything fails, so the setup screen can surface them
 * all at once rather than one per submit.
 *
 * @param macNodeId the Mac's iroh NodeId as entered, case-insensitive.
 * @param alpn the data-plane ALPN, defaulting to [ConnectionSettings.DEFAULT_ALPN].
 * @param relayUrl the relay URL, or blank to use the default relays.
 * @return the validated settings, or the set of field errors.
 */
fun parseConnectionSettings(
    macNodeId: String,
    alpn: String = ConnectionSettings.DEFAULT_ALPN,
    relayUrl: String = "",
): ConnectionSettingsResult {
    val node = macNodeId.trim().lowercase()
    val trimmedAlpn = alpn.trim()
    val trimmedRelay = relayUrl.trim()
    val errors =
        buildSet {
            when {
                node.isEmpty() -> add(SettingsError.MISSING_MAC_NODE_ID)
                !NODE_ID_PATTERN.matches(node) -> add(SettingsError.MALFORMED_MAC_NODE_ID)
            }
            if (trimmedAlpn.isEmpty()) add(SettingsError.BLANK_ALPN)
            if (trimmedRelay.isNotEmpty() && !isHttpUrl(trimmedRelay)) {
                add(SettingsError.MALFORMED_RELAY_URL)
            }
        }
    if (errors.isNotEmpty()) return ConnectionSettingsResult.Invalid(errors)
    return ConnectionSettingsResult.Valid(
        ConnectionSettings(
            macNodeId = node,
            alpn = trimmedAlpn,
            relayUrl = trimmedRelay.ifEmpty { null },
        ),
    )
}

private fun isHttpUrl(value: String): Boolean =
    try {
        val uri = URI(value)
        uri.scheme?.lowercase() in setOf("http", "https") && !uri.host.isNullOrBlank()
    } catch (_: URISyntaxException) {
        false
    }
