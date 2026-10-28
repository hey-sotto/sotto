// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.onboarding

import android.content.Context
import android.os.Build
import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.createSavedStateHandle
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.doyledit.sotto.storekey.AndroidStoreKeyVault
import com.doyledit.sotto.storekey.StoreKeyBackup
import com.doyledit.sotto.storekey.VaultStoreKeyBackup
import com.doyledit.sotto.tools.ShizukuGrantState
import com.doyledit.sotto.ui.settings.KeyBackupController
import com.doyledit.sotto.ui.settings.KeyBackupIntent
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.launch

/**
 * Drives first-run onboarding (issue #298): the welcome, the primed grants (microphone, the
 * wake word, notifications, the notification listener, Shizuku), the optional store-key restore
 * (#371), and guided pairing.
 *
 * Two rules shape the machine. **Nothing is mandatory**: [onSkip] moves past any step without
 * asking, matching the design's "a fresh install can talk and answer, nothing more". And **a
 * grant already held is never asked for twice**: on a satisfied step the primary button simply
 * continues, so a reinstall over existing grants walks straight through.
 *
 * Prompt answers do not come back through the caller: a permission dialog resolves into the
 * activity, a listener toggle happens over in system settings, and pairing is a separate screen.
 * So [refresh] is the single re-probe point, called on every resume and after every result, and
 * it is what carries a satisfied step forward. [OnboardingUiState.declined] is set only when a
 * prompt this flow launched came back empty-handed, so an ordinary resume never looks like a no.
 *
 * Two of the steps send the user out of the app entirely (system settings, the Shizuku app),
 * which is exactly when a low-memory phone reclaims the process, so the step reached is kept in
 * [savedState] and restored rather than dropping the user back on the welcome.
 *
 * Arguments:
 *     completion: Where "the user finished onboarding" is recorded, written once at the end.
 *     probe: The live grant read.
 *     shizuku: The Shizuku grant prompt (it has no activity-result path of its own).
 *     storeKeyBackup: Opens a backup file and installs its key, for the restore step.
 *     savedState: Survives process death; holds the step reached.
 *     sdkInt: The device API level, which decides whether the notifications step exists.
 */
class OnboardingViewModel(
    private val completion: OnboardingCompletion,
    private val probe: OnboardingGrantProbe,
    private val shizuku: ShizukuGrantRequest,
    storeKeyBackup: StoreKeyBackup,
    private val savedState: SavedStateHandle = SavedStateHandle(),
    sdkInt: Int = Build.VERSION.SDK_INT,
) : ViewModel() {
    private val _state =
        MutableStateFlow(
            OnboardingUiState(
                step = restoredStep(savedState, sdkInt),
                steps = stepsFor(sdkInt),
                grants = probe.read(),
            ),
        )

    /** The screen's single source of truth. */
    val state: StateFlow<OnboardingUiState> = _state.asStateFlow()

    private val _effects = Channel<OnboardingEffect>(Channel.BUFFERED)

    /** The one-shot effects the screen acts on (launch a dialog, leave the flow). */
    val effects: Flow<OnboardingEffect> = _effects.receiveAsFlow()

    // The restore step's file pick and passphrase prompt: the same flow as the Settings restore,
    // so the two cannot drift. Private, folded into [state] and [effects] in init, so the screen
    // reads one of each. Its answer arrives through the restore callback, not a resume, because
    // the prompt lives on this screen rather than in another activity. The callback re-probes so
    // the step reads as satisfied, then moves on to pairing.
    private val keyBackup =
        KeyBackupController(storeKeyBackup, viewModelScope) {
            _state.value = _state.value.copy(grants = probe.read())
            if (_state.value.step == OnboardingStep.RestoreKey) advance()
        }

    init {
        viewModelScope.launch {
            keyBackup.state.collect { current -> _state.value = _state.value.copy(keyBackup = current) }
        }
        viewModelScope.launch {
            keyBackup.effects.collect { effect -> _effects.send(OnboardingEffect.KeyBackup(effect)) }
        }
    }

    /**
     * Apply a user action on the restore step's prompt.
     *
     * Arguments:
     *     intent: What the user did.
     */
    fun onKeyBackup(intent: KeyBackupIntent) {
        keyBackup.handle(intent)
    }

    /**
     * Re-read the grants. Called on every resume, and after each prompt resolves. When it
     * answers a prompt this flow launched, a now-satisfied step carries forward and an
     * unsatisfied one is marked [OnboardingUiState.declined] and left on screen.
     */
    fun refresh() {
        val before = _state.value
        val grants = probe.read()
        val satisfied = before.step.isSatisfiedBy(grants)
        _state.value =
            before.copy(
                grants = grants,
                asking = false,
                declined = before.asking && !satisfied,
            )
        if (before.asking && satisfied) advance()
    }

    /** The step's primary action: continue when it is satisfied, otherwise ask for its grant. */
    fun onPrimary() {
        val current = _state.value
        when {
            current.step == OnboardingStep.Done -> {
                completion.markComplete()
                emit(OnboardingEffect.Finished)
            }
            current.satisfied -> advance()
            else -> ask(current.step)
        }
    }

    /** Move past the current step without asking for anything. */
    fun onSkip() {
        if (_state.value.step == OnboardingStep.Done) return
        advance()
    }

    /** Step back, skipping steps this device does not show. A no-op on the first step. */
    fun onBack() {
        val current = _state.value
        val previous = current.steps.getOrNull(current.steps.indexOf(current.step) - 1) ?: return
        moveTo(previous)
    }

    private fun ask(step: OnboardingStep) {
        // Not an ask in the refresh() sense, so `asking` is never set for it: the file picker is
        // another activity, coming back from it is an ordinary resume, and with `asking` set that
        // resume would read as a refusal while the passphrase prompt is still waiting.
        if (step == OnboardingStep.RestoreKey) {
            _state.value = _state.value.copy(declined = false)
            keyBackup.handle(KeyBackupIntent.StartRestore)
            return
        }
        _state.value = _state.value.copy(asking = true, declined = false)
        when (step) {
            OnboardingStep.Microphone -> emit(OnboardingEffect.RequestPermission(OnboardingPermissions.MICROPHONE))
            OnboardingStep.WakeWord -> emit(OnboardingEffect.OpenEnrollment)
            OnboardingStep.Notifications ->
                emit(OnboardingEffect.RequestPermission(OnboardingPermissions.NOTIFICATIONS))
            OnboardingStep.NotificationListener -> emit(OnboardingEffect.OpenNotificationListenerSettings)
            OnboardingStep.Shizuku -> askShizuku()
            OnboardingStep.Pairing -> emit(OnboardingEffect.OpenPairing)
            // Welcome and Done are always satisfied, and RestoreKey returned above, so none of
            // them reach here.
            OnboardingStep.Welcome, OnboardingStep.Done, OnboardingStep.RestoreKey -> advance()
        }
    }

    // With no Shizuku binder running there is nothing to prompt against (docs/specs/tools.md
    // 6.2: the privileged service is one the user starts, and the app cannot arrange it). The
    // step has explained that, so the button steps aside rather than dead-ending on a no-op.
    private fun askShizuku() {
        if (_state.value.grants.shizuku == ShizukuGrantState.Unavailable) {
            _state.value = _state.value.copy(asking = false)
            advance()
            return
        }
        viewModelScope.launch {
            shizuku.request()
            refresh()
        }
    }

    private fun advance() {
        val current = _state.value
        val next =
            current.steps.getOrNull(current.steps.indexOf(current.step) + 1) ?: OnboardingStep.Done
        moveTo(next)
    }

    // Every step change goes through here, so the persisted step and the state can never
    // disagree, and a pending ask never survives a move to a different screen.
    private fun moveTo(step: OnboardingStep) {
        savedState[KEY_STEP] = step.name
        _state.value = _state.value.copy(step = step, asking = false, declined = false)
    }

    private fun emit(effect: OnboardingEffect) {
        _effects.trySend(effect)
    }

    companion object {
        private const val KEY_STEP = "step"

        // A step saved by an older build, or one this device does not show, falls back to the
        // start rather than stranding the flow on a screen that is not in its own step list.
        private fun restoredStep(
            savedState: SavedStateHandle,
            sdkInt: Int,
        ): OnboardingStep {
            val name = savedState.get<String>(KEY_STEP) ?: return OnboardingStep.Welcome
            val step = OnboardingStep.entries.firstOrNull { it.name == name }
            return step?.takeIf { it in stepsFor(sdkInt) } ?: OnboardingStep.Welcome
        }

        /** Build the flow over this device's live grants. */
        fun factory(context: Context): ViewModelProvider.Factory {
            val app = context.applicationContext
            return viewModelFactory {
                initializer {
                    OnboardingViewModel(
                        completion = OnboardingCompletionStore(app),
                        probe = deviceGrantProbe(app),
                        shizuku = deviceShizukuGrantRequest(),
                        // The same process-wide vault the deliverer reads, so the restored key is
                        // the one pairing's first connect hands the Mac.
                        storeKeyBackup = VaultStoreKeyBackup(AndroidStoreKeyVault.forContext(app)),
                        savedState = createSavedStateHandle(),
                    )
                }
            }
        }
    }
}
