// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.onboarding

import android.Manifest
import android.os.Build
import com.doyledit.sotto.tools.ShizukuGrantState
import com.doyledit.sotto.ui.settings.KeyBackupEffect
import com.doyledit.sotto.ui.settings.KeyBackupUiState

/**
 * One step of the first-run flow (issue #298). The order here is the order the user walks:
 * an explanation, then the grants the assistant needs to be useful (cheapest and most
 * obviously necessary first), then the link to the Mac, then a hand-off into the app.
 *
 * Priming is explanation, never coercion. Every grant step is skippable, because the design's
 * posture is that a fresh install can talk and answer and nothing more, and each capability is
 * opted into afterwards on the Tools screen.
 */
enum class OnboardingStep {
    /** What Sotto is and what stays on the user's own hardware. Nothing is asked here. */
    Welcome,

    /** `RECORD_AUDIO`, the one grant voice mode cannot work without. */
    Microphone,

    /** Optional "Hey Sotto" enrollment: calibrate the wake threshold and set up voice match. */
    WakeWord,

    /** `POST_NOTIFICATIONS` (Android 13+), so the ongoing link notification is visible. */
    Notifications,

    /** The notification-listener special access, granted in system settings, not a dialog. */
    NotificationListener,

    /** The optional Shizuku bridge behind the elevated tool tier (docs/specs/tools.md 6.2). */
    Shizuku,

    /**
     * Optional: restore the store-encryption key from a backup (issue #371). It sits before
     * pairing on purpose. Once paired, the phone sends a locked Mac whatever key it holds,
     * minting a fresh one if it has none, and the Mac cannot yet tell a wrong key (#372), so a
     * returning user who paired first would unlock their Mac with a key that opens nothing.
     */
    RestoreKey,

    /** The QR + SAS ceremony that gives the phone a Mac to dial (docs/specs/transport.md 4). */
    Pairing,

    /** The closing summary; leaving it is what records onboarding as done. */
    Done,
}

/** The runtime permissions the priming steps ask for. */
object OnboardingPermissions {
    /** Voice capture. */
    const val MICROPHONE: String = Manifest.permission.RECORD_AUDIO

    /** Posting the ongoing link notification. Android 13+ only. */
    const val NOTIFICATIONS: String = Manifest.permission.POST_NOTIFICATIONS
}

/**
 * The grants the flow primes, as this phone holds them right now. Read fresh on every resume,
 * since three of the five can move outside the app (a system-settings toggle, the Shizuku app,
 * a pairing screen).
 *
 * Arguments:
 *     microphone: Whether `RECORD_AUDIO` is granted.
 *     wakeWordEnabled: Whether the "Hey Sotto" wake word has been turned on (enrollment did it).
 *     notifications: Whether `POST_NOTIFICATIONS` is granted (always true before Android 13).
 *     notificationListener: Whether the Sotto notification listener is enabled and bound.
 *     shizuku: The elevated bridge's grant state.
 *     paired: Whether a Mac has been paired, so the phone has a peer to dial.
 *     storeKey: Whether this phone already holds a store-encryption key (restored, or minted).
 */
data class OnboardingGrants(
    val microphone: Boolean = false,
    val wakeWordEnabled: Boolean = false,
    val notifications: Boolean = false,
    val notificationListener: Boolean = false,
    val shizuku: ShizukuGrantState = ShizukuGrantState.Unavailable,
    val paired: Boolean = false,
    val storeKey: Boolean = false,
)

/** Reads the live [OnboardingGrants] off the device; unit tests supply a fake. */
fun interface OnboardingGrantProbe {
    /** The grants held right now. */
    fun read(): OnboardingGrants
}

/**
 * Asks the user for the Shizuku grant. Unlike the runtime permissions, Shizuku prompts through
 * its own client rather than an activity result, so the flow can drive it directly.
 */
fun interface ShizukuGrantRequest {
    /** Prompt for the grant, returning once the user has answered. */
    suspend fun request()
}

/** Persists whether first-run onboarding has been completed, so it is shown exactly once. */
interface OnboardingCompletion {
    /** Whether the user has already been through the flow. */
    fun isComplete(): Boolean

    /** Record that the flow finished. */
    fun markComplete()
}

/**
 * The immutable first-run state (the MVI shape from CLAUDE.md).
 *
 * Arguments:
 *     step: The step on screen.
 *     steps: The steps this device actually shows, in order (see [stepsFor]).
 *     grants: The grants held as of the last probe.
 *     asking: True while a prompt this flow launched is unanswered.
 *     declined: True when the last prompt came back without the grant. Copy only: the flow
 *         still moves on when the user chooses to, since nothing here is mandatory.
 *     keyBackup: The restore step's passphrase prompt and last outcome.
 */
data class OnboardingUiState(
    val step: OnboardingStep = OnboardingStep.Welcome,
    val steps: List<OnboardingStep> = emptyList(),
    val grants: OnboardingGrants = OnboardingGrants(),
    val asking: Boolean = false,
    val declined: Boolean = false,
    val keyBackup: KeyBackupUiState = KeyBackupUiState(),
) {
    /** True when the current step needs nothing more from the user. */
    val satisfied: Boolean
        get() = step.isSatisfiedBy(grants)

    /** The current step's 0-based position in [steps], for the progress indicator. */
    val position: Int
        get() = steps.indexOf(step).coerceAtLeast(0)
}

/** True for the steps that actually ask the OS (or the Mac) for something. */
val OnboardingStep.primesAGrant: Boolean
    get() = this != OnboardingStep.Welcome && this != OnboardingStep.Done

/**
 * Whether [grants] already covers this step, in which case its primary button continues
 * instead of prompting. [OnboardingStep.Welcome] and [OnboardingStep.Done] ask for nothing,
 * so they are always satisfied.
 *
 * Arguments:
 *     grants: The grants held right now.
 */
fun OnboardingStep.isSatisfiedBy(grants: OnboardingGrants): Boolean =
    when (this) {
        OnboardingStep.Welcome, OnboardingStep.Done -> true
        OnboardingStep.Microphone -> grants.microphone
        // Enrollment is optional, so "satisfied" means the wake word ended up on; a skip still
        // carries the flow forward, and turning it on later (from Settings) is always available.
        OnboardingStep.WakeWord -> grants.wakeWordEnabled
        OnboardingStep.Notifications -> grants.notifications
        OnboardingStep.NotificationListener -> grants.notificationListener
        OnboardingStep.Shizuku -> grants.shizuku == ShizukuGrantState.Granted
        OnboardingStep.Pairing -> grants.paired
        // A key already here means there is nothing to restore into, and restoring would replace
        // it, so the step continues rather than inviting an overwrite.
        OnboardingStep.RestoreKey -> grants.storeKey
    }

/**
 * The steps to show on a device running [sdkInt]. `POST_NOTIFICATIONS` does not exist before
 * Android 13, where notifications are posted without a runtime grant, so priming it there would
 * be a screen with nothing behind its button.
 *
 * Arguments:
 *     sdkInt: The device's API level.
 */
fun stepsFor(sdkInt: Int): List<OnboardingStep> =
    OnboardingStep.entries.filter { step ->
        step != OnboardingStep.Notifications || sdkInt >= Build.VERSION_CODES.TIRAMISU
    }

/** The one-shot effects the flow hands to the screen (CLAUDE.md: effects, not state). */
sealed interface OnboardingEffect {
    /**
     * Launch the system permission dialog.
     *
     * Arguments:
     *     permission: The `android.permission.*` string to request.
     */
    data class RequestPermission(val permission: String) : OnboardingEffect

    /** Open the system notification-listener settings screen (there is no dialog for it). */
    data object OpenNotificationListenerSettings : OnboardingEffect

    /** Open the pairing screen (the QR + SAS ceremony). */
    data object OpenPairing : OnboardingEffect

    /** Open wake-word enrollment (threshold calibration and the optional voice match). */
    data object OpenEnrollment : OnboardingEffect

    /** Onboarding is done; leave for the conversation. */
    data object Finished : OnboardingEffect

    /**
     * A file action from the restore step, which only a live screen can carry out.
     *
     * Arguments:
     *     effect: The pick (or save) to run.
     */
    data class KeyBackup(val effect: KeyBackupEffect) : OnboardingEffect
}
