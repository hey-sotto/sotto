// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

import com.doyledit.sotto.settings.AppPreferences
import com.doyledit.sotto.settings.TextSizeOption
import com.doyledit.sotto.storekey.RotationStatus
import com.doyledit.sotto.voice.VoicePreferences

/**
 * What the About section shows. Read off the installed package rather than a compiled-in
 * constant, so a build always reports the version it actually is.
 *
 * Arguments:
 *     versionName: The human version, for example `0.9.1`.
 *     versionCode: The monotonic build number.
 *     packageName: The application id.
 */
data class AboutInfo(
    val versionName: String = "",
    val versionCode: Long = 0,
    val packageName: String = "",
) {
    /** The project's license, which the AGPL requires this build to state. */
    val license: String get() = LICENSE

    /** The published privacy policy, which Google Play requires to be reachable from inside the app. */
    val privacyPolicyUrl: String get() = PRIVACY_POLICY_URL

    private companion object {
        const val LICENSE = "AGPL-3.0-only"
        const val PRIVACY_POLICY_URL = "https://sotto.doyled-it.com/privacy.html"
    }
}

/** A settings action that cannot be undone, so it is asked about before it runs. */
enum class DestructiveAction {
    /** Forget the paired Mac, keeping local preferences and tool toggles. */
    UNPAIR,

    /** Clear every local store and return the app to its fresh-install state. */
    ERASE,
}

/**
 * The settings screen's immutable state (the MVI shape from CLAUDE.md).
 *
 * Arguments:
 *     paired: Whether a Mac has been paired, so the phone has a peer to dial.
 *     macNodeId: The paired Mac's NodeId, or null when unpaired. Nothing is shown as if it were
 *         a Mac before pairing: dial trust comes only from pairing (docs/specs/transport.md 5).
 *     macAddresses: The paired Mac's direct-address hints.
 *     macRelayUrl: The relay the paired Mac advertised, which the override replaces.
 *     preferences: The app-wide preferences (theme, text scale, relay override).
 *     voice: The voice defaults, shared with the in-conversation voice sheet.
 *     relayInput: The relay field as typed; it is only stored once saved.
 *     relayInvalid: True when the last save attempt was not an http or https URL.
 *     relaySaved: True just after a successful save, for the confirmation line.
 *     confirming: The destructive action awaiting confirmation, or null.
 *     about: The installed build's identity.
 *     keyBackup: The store-key backup section: its passphrase prompt and last outcome.
 *     keyMismatch: True when the Mac refused this phone's key as not matching its data.
 *     keyRetry: How the last Retry went, or null before one.
 *     rotation: The store-key rotation section: progress, last result, what it still owes.
 *     confirmingRotation: The rotate-key confirmation dialog is open.
 *     macTranscription: Whether dictation may go to the paired Mac for recognition.
 *     macNoticeVisible: The one-time notice about that has not been acknowledged yet.
 */
data class SettingsUiState(
    val paired: Boolean = false,
    val macNodeId: String? = null,
    val macAddresses: List<String> = emptyList(),
    val macRelayUrl: String? = null,
    val preferences: AppPreferences = AppPreferences(),
    val voice: VoicePreferences = VoicePreferences(),
    val relayInput: String = "",
    val relayInvalid: Boolean = false,
    val relaySaved: Boolean = false,
    val confirming: DestructiveAction? = null,
    val about: AboutInfo = AboutInfo(),
    val keyBackup: KeyBackupUiState = KeyBackupUiState(),
    val keyMismatch: Boolean = false,
    val keyRetry: KeyRetryStatus? = null,
    val rotation: RotationStatus = RotationStatus(),
    val confirmingRotation: Boolean = false,
    val macTranscription: Boolean = true,
    val macNoticeVisible: Boolean = true,
) {
    /** The offered text size the stored scale reads as, for the chips. */
    val textSize: TextSizeOption get() = preferences.textSize
}

/** How the last Retry of key delivery went, shown beside the key-mismatch message. */
enum class KeyRetryStatus {
    /** The key is being offered to the Mac. */
    SENDING,

    /** The Mac accepted the key and is unlocked. */
    UNLOCKED,

    /** The Mac was already unlocked, so nothing was sent. */
    ALREADY_UNLOCKED,

    /** The Mac could not be reached, so nothing was checked. */
    NOT_REACHABLE,

    /** The key could not be sent for another reason. */
    FAILED,

    /** The Mac refused the key again. */
    STILL_MISMATCHED,
}

/** The one-shot effects settings hands to the screen (CLAUDE.md: effects, not state). */
sealed interface SettingsEffect {
    /**
     * The wake-word preference moved, so the microphone foreground service has to follow it.
     * The screen owns that, since starting a foreground service needs a live Android context.
     *
     * Arguments:
     *     enabled: Whether the wake word should now be listening.
     */
    data class WakeWordChanged(val enabled: Boolean) : SettingsEffect

    /** Every local store was cleared, so the app restarts at first-run onboarding. */
    data object Erased : SettingsEffect

    /**
     * A file action from the key-backup section, which only a live screen can carry out.
     *
     * Arguments:
     *     effect: The save or pick to run.
     */
    data class KeyBackup(val effect: KeyBackupEffect) : SettingsEffect
}
