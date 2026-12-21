// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

import android.content.Context
import android.content.pm.PackageInfo
import android.os.Build
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.doyledit.sotto.settings.AppPreferencesStore
import com.doyledit.sotto.settings.LocalDataEraser
import com.doyledit.sotto.settings.RelayOverrideResult
import com.doyledit.sotto.settings.TextSizeOption
import com.doyledit.sotto.settings.ThemeMode
import com.doyledit.sotto.settings.parseRelayOverride
import com.doyledit.sotto.storekey.AndroidStoreKeyVault
import com.doyledit.sotto.storekey.KeyRotation
import com.doyledit.sotto.storekey.KeyRotationController
import com.doyledit.sotto.storekey.Outcome
import com.doyledit.sotto.storekey.RotationOutcome
import com.doyledit.sotto.storekey.StoreKeyBackup
import com.doyledit.sotto.storekey.StoreKeyDeliverer
import com.doyledit.sotto.storekey.StoreKeyDelivery
import com.doyledit.sotto.storekey.VaultStoreKeyBackup
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.voice.VoicePreferences
import com.doyledit.sotto.voice.VoicePreferencesStore
import com.doyledit.sotto.voice.macstt.MacStt
import com.doyledit.sotto.voice.macstt.MacTranscriptionSettings
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.launch
import java.io.File

/**
 * Drives the settings screen (issue #299): the paired Mac, appearance, voice defaults, the relay
 * override, About, and the two destructive actions.
 *
 * Preferences have no save button. Every choice is written through to its store the moment it is
 * made, and the stores are the process-wide ones the rest of the app reads, so a text size chosen
 * here is the transcript's size and a voice chosen here is the voice sheet's voice.
 *
 * The relay is the exception: a URL is only stored once it parses, so a half-typed address never
 * becomes the relay the link tries to use.
 *
 * Unpairing and erasing are not undoable, so each is a two-step [ask] then [confirm]; nothing
 * happens until the user confirms the specific action they asked for.
 *
 * Arguments:
 *     preferences: The app-wide preference store (theme, text scale, relay override).
 *     voice: The voice defaults, shared with the in-conversation voice sheet.
 *     macTranscription: The Mac speech recognition toggle and its one-time notice.
 *     eraser: The unpair and erase actions, as file and preference deletes.
 *     pairedPeer: Reads the paired Mac; re-read on every resume, since pairing happens elsewhere.
 *     about: The installed build's identity.
 *     storeKeyBackup: Seals and installs the store-encryption key for the key-backup section.
 *     rotation: The process-wide key rotation, driven from the key-backup section.
 *     keyDelivery: The process-wide key deliverer; its key-mismatch state is shown in the
 *         key-backup section, and a restored key or a Retry sends the key again through it.
 */
@Suppress("LongParameterList", "TooManyFunctions") // seam-injection point; one intent per setting
class SettingsViewModel(
    private val preferences: AppPreferencesStore,
    private val voice: VoicePreferencesStore,
    private val macTranscription: MacTranscriptionSettings,
    private val eraser: LocalDataEraser,
    private val pairedPeer: () -> MacPeer?,
    about: AboutInfo,
    storeKeyBackup: StoreKeyBackup,
    private val keyDelivery: StoreKeyDeliverer,
    private val rotation: KeyRotationController,
) : ViewModel() {
    // The key-backup flow (issue #371). Its own state holder rather than more fields here: its
    // prompt, effects, and refusals have nothing to do with the rest of settings, and the split
    // keeps its rules testable on their own. Private, folded into [state] and [effects] below, so
    // the screen still reads one of each. Its work runs in [viewModelScope], so a passphrase
    // derivation survives a rotation mid-export.
    private val keyBackup =
        KeyBackupController(storeKeyBackup, viewModelScope) {
            // A different key is now installed. Offer it to the Mac at once (a no-op unless the
            // Mac is locked) rather than waiting for the next connect.
            // The old result describes a key that is gone.
            dropRetryResult()
            viewModelScope.launch { keyDelivery.redeliver() }
        }

    // The controller's state as it came, before a stale "Restored" is hidden (see below).
    private var backupState = KeyBackupUiState()

    // Bumped by every clear of the Retry line (and by each new Retry), so a Retry still running
    // when the state it described is cleared does not write its result back afterward.
    private var retryEpoch = 0

    // The epoch of the newest Retry started, to tell a stale request from a newer one.
    private var latestRetry = 0

    // The Mac the Retry line was last about, so a re-pair is noticed even when a delivery had
    // already dropped the hold before Settings resumed.
    private var knownPeerId: String? = pairedPeer()?.nodeId

    // The rotation outcome last seen, so a fresh success (and only that) opens the backup export.
    private var lastRotationOutcome: RotationOutcome? = null

    // Whether the owed-backup export has been offered this session, so a dismissed one is not
    // reopened on every resume.
    private var owedBackupOffered = false

    // The delivery count as of the last Retry result, so that result survives its own delivery.
    private var settledDeliveries = keyDelivery.deliveries.value

    private val _state =
        MutableStateFlow(
            SettingsUiState(
                preferences = preferences.state.value,
                voice = voice.state.value,
                relayInput = preferences.state.value.relayUrl.orEmpty(),
                about = about,
                macTranscription = macTranscription.enabled(),
                macNoticeVisible = !macTranscription.noticeSeen(),
            ).withPeer(pairedPeer()),
        )

    /** The screen's single source of truth. */
    val state: StateFlow<SettingsUiState> = _state.asStateFlow()

    private val _effects = Channel<SettingsEffect>(Channel.BUFFERED)

    /** The one-shot effects the screen acts on. */
    val effects: Flow<SettingsEffect> = _effects.receiveAsFlow()

    init {
        // The stores are shared, so a pinch in the transcript or a change in the voice sheet has
        // to land here too rather than leaving a stale chip selected.
        viewModelScope.launch {
            preferences.state.collect { current -> _state.value = _state.value.copy(preferences = current) }
        }
        viewModelScope.launch {
            voice.state.collect { current -> _state.value = _state.value.copy(voice = current) }
        }
        viewModelScope.launch {
            keyBackup.state.collect { current ->
                backupState = current
                // A written backup file is the only thing that settles the owed backup.
                val digest = current.exportedDigest
                if (current.notice == KeyBackupNotice.EXPORTED && digest != null && _state.value.rotation.backupOwed) {
                    viewModelScope.launch { rotation.backupDone(digest) }
                }
                reconcileKeyBackup()
            }
        }
        viewModelScope.launch {
            // A delivery that was not this screen's Retry has changed what a result described.
            keyDelivery.deliveries.collect { count ->
                if (count > settledDeliveries && _state.value.keyRetry != KeyRetryStatus.SENDING) {
                    dropRetryResult()
                }
            }
        }
        viewModelScope.launch {
            keyDelivery.keyMismatch.collect { current ->
                _state.value = _state.value.copy(keyMismatch = current)
                reconcileKeyBackup()
            }
        }
        viewModelScope.launch {
            rotation.status.collect { current ->
                _state.value = _state.value.copy(rotation = current)
                val outcome = current.outcome
                // The new key is the phone's only lasting copy: back it up straight away.
                if (outcome == RotationOutcome.Rotated && lastRotationOutcome != RotationOutcome.Rotated &&
                    current.backupOwed
                ) {
                    owedBackupOffered = true
                    startExport()
                }
                lastRotationOutcome = outcome
            }
        }
        viewModelScope.launch {
            keyBackup.effects.collect { effect -> _effects.send(SettingsEffect.KeyBackup(effect)) }
        }
    }

    /**
     * Apply a user action in the key-backup section.
     *
     * Arguments:
     *     intent: What the user did.
     */
    fun onKeyBackup(intent: KeyBackupIntent) {
        when (intent) {
            KeyBackupIntent.StartExport -> startExport()
            // A restore replaces the key a promotion is about to replace: never both at once.
            KeyBackupIntent.StartRestore -> if (!_state.value.rotation.destructiveBlocked) keyBackup.handle(intent)
            else -> keyBackup.handle(intent)
        }
    }

    // The active key is the OLD one until a rotation settles, and no longer opens the Mac's store
    // once the Mac committed, so a file made now could be the wrong key. Refused until it is settled.
    private fun startExport() {
        // The controller's own status, not the folded state: that flow may not have caught up yet.
        val rotating = rotation.status.value
        if (rotating.inFlight || rotating.unresolved) return
        keyBackup.handle(KeyBackupIntent.StartExport)
    }

    /** Ask before rotating the Mac's store key; nothing is sent until [rotateKey]. */
    fun askRotateKey() {
        if (_state.value.rotation.inFlight) return
        _state.value = _state.value.copy(confirmingRotation = true)
    }

    /** Back out of the rotate-key confirmation. */
    fun dismissRotateKey() {
        _state.value = _state.value.copy(confirmingRotation = false)
    }

    /**
     * Rotate the Mac's store key. Ignored while a rotation is already running. The rotation runs in
     * the controller's own scope, so leaving this screen does not drop the Mac's answer; this
     * only observes it.
     */
    fun rotateKey() {
        _state.value = _state.value.copy(confirmingRotation = false)
        rotation.startRotation()
    }

    /** Dismiss the last rotation result message. */
    fun dismissRotationResult() {
        rotation.clearOutcome()
    }

    // A restore that the Mac still refuses is not a success to report: "Restored" beside the
    // mismatch message would tell the owner the problem is fixed.
    private fun reconcileKeyBackup() {
        val shown =
            if (_state.value.keyMismatch && backupState.notice == KeyBackupNotice.RESTORED) {
                backupState.copy(notice = null)
            } else {
                backupState
            }
        _state.value = _state.value.copy(keyBackup = shown)
    }

    private fun dropRetryResult(keepSending: Boolean = false) {
        retryEpoch++
        if (keepSending && _state.value.keyRetry == KeyRetryStatus.SENDING) return
        _state.value = _state.value.copy(keyRetry = null)
    }

    /** Clear a held key mismatch and offer the phone's key to the Mac once more. */
    fun retryKeyDelivery() {
        // The epoch and the Sending line belong to this tap, so they are set before the
        // coroutine is launched rather than whenever its dispatcher gets to it.
        val epoch = ++retryEpoch
        latestRetry = epoch
        _state.value = _state.value.copy(keyRetry = KeyRetryStatus.SENDING)
        viewModelScope.launch {
            val result =
                when (keyDelivery.redeliver()) {
                    Outcome.Delivered -> KeyRetryStatus.UNLOCKED
                    Outcome.AlreadyUnlocked -> KeyRetryStatus.ALREADY_UNLOCKED
                    Outcome.NotLocked -> KeyRetryStatus.NOT_REACHABLE
                    Outcome.Failed -> KeyRetryStatus.FAILED
                    Outcome.KeyMismatch -> KeyRetryStatus.STILL_MISMATCHED
                }
            // An unpair, restore or re-pair while this ran cleared the line it was about.
            if (epoch != retryEpoch) {
                // Discarded. A clear that kept the Sending line up (see refresh) leaves it for
                // this request to take down, unless a newer Retry has taken it over.
                if (epoch == latestRetry && _state.value.keyRetry == KeyRetryStatus.SENDING) {
                    _state.value = _state.value.copy(keyRetry = null)
                }
                return@launch
            }
            settledDeliveries = keyDelivery.deliveries.value
            _state.value = _state.value.copy(keyRetry = result)
        }
    }

    /**
     * Re-read the paired Mac. Called on resume, since pairing happens on another screen, which
     * is also where a re-pair makes a held key mismatch (set for the old Mac) stale.
     */
    fun refresh() {
        val peer = pairedPeer()
        _state.value = _state.value.withPeer(peer)
        if (peer?.nodeId != knownPeerId) {
            knownPeerId = peer?.nodeId
            // A Retry in flight keeps its Sending line (and the disabled button) until that
            // request ends; its result is discarded by the epoch.
            dropRetryResult(keepSending = true)
            // A result about the old Mac is not about this one.
            rotation.clearOutcome()
        }
        viewModelScope.launch {
            if (keyDelivery.revalidate()) dropRetryResult()
        }
        viewModelScope.launch {
            // Read the pending slot first: the settle below can wait 15 s on a half-open link,
            // and until then the export must already know a rotation is unsettled.
            rotation.refresh()
            // A pending key on a Mac that stayed unlocked is settled by asking it directly; an
            // unlock settles one on a Mac that was locked, and refresh reads either result.
            rotation.settlePending()
            val owed = rotation.status.value.backupOwed
            if (owed && !owedBackupOffered && _state.value.keyBackup.prompt == null) {
                owedBackupOffered = true
                // The same guards as the Export button: not mid-rotation, not while unsettled.
                startExport()
            }
        }
    }

    /** Choose how dark the canvas is. */
    fun setTheme(theme: ThemeMode) {
        preferences.setTheme(theme)
    }

    /** Choose the default message text size. */
    fun setTextSize(size: TextSizeOption) {
        preferences.setTextScale(size.scale)
    }

    /**
     * Change a voice default (voice, pace, input mode, wake word).
     *
     * The wake word is not just a stored flag: it decides whether a foreground service holds the
     * microphone open. Persisting it without acting would leave the mic listening after the user
     * switched it off, so the change is reported as an effect for the screen to apply.
     */
    fun setVoice(voicePreferences: VoicePreferences) {
        val wakeWordWas = voice.state.value.wakeWord
        voice.update(voicePreferences)
        if (voicePreferences.wakeWord != wakeWordWas) {
            _effects.trySend(SettingsEffect.WakeWordChanged(voicePreferences.wakeWord))
        }
    }

    /** Turn Mac speech recognition on or off. Takes effect on the next capture. */
    fun setMacTranscription(enabled: Boolean) {
        macTranscription.setEnabled(enabled)
        _state.value = _state.value.copy(macTranscription = macTranscription.enabled())
    }

    /** Dismiss the one-time notice for good. The toggle is left as it is. */
    fun acknowledgeMacNotice() {
        macTranscription.acknowledgeNotice()
        _state.value = _state.value.copy(macNoticeVisible = !macTranscription.noticeSeen())
    }

    /** Record the relay field as typed, clearing the last save result. */
    fun onRelayInputChange(input: String) {
        _state.value = _state.value.copy(relayInput = input, relayInvalid = false, relaySaved = false)
    }

    /** Validate and store the relay override; a malformed URL leaves the stored one alone. */
    fun saveRelay() {
        when (val result = parseRelayOverride(_state.value.relayInput)) {
            is RelayOverrideResult.Valid -> {
                preferences.setRelayUrl(result.relayUrl)
                _state.value = _state.value.copy(relayInvalid = false, relaySaved = true)
            }

            RelayOverrideResult.Invalid -> _state.value = _state.value.copy(relayInvalid = true, relaySaved = false)
        }
    }

    /** Ask before running a destructive action; nothing happens until [confirm]. */
    fun ask(action: DestructiveAction) {
        // Only a request or promotion in flight waits. An unresolved rotation must not trap the
        // owner (a Mac that never answers): the action runs under the delivery lock instead.
        if (_state.value.rotation.destructiveBlocked) return
        _state.value = _state.value.copy(confirming = action)
    }

    /** Back out of a destructive action, changing nothing. */
    fun dismiss() {
        _state.value = _state.value.copy(confirming = null)
    }

    /**
     * Run the destructive action the user was asked about, if any.
     *
     * The dialog closes first: revoking trust talks to the sidecar, so the work suspends, and
     * leaving the dialog up until it returns would invite a second confirming tap.
     */
    fun confirm() {
        val action = _state.value.confirming ?: return
        _state.value = _state.value.copy(confirming = null)
        viewModelScope.launch {
            val wakeWordWas = voice.state.value.wakeWord
            // Under the delivery lock, so it waits for a rotation or a promotion in flight rather
            // than racing it.
            keyDelivery.exclusive {
                when (action) {
                    DestructiveAction.UNPAIR -> eraser.unpair()
                    DestructiveAction.ERASE -> eraser.eraseEverything()
                }
            }
            // A new Mac, or a new key after an erase, has not refused anything yet.
            keyDelivery.forgetMismatch()
            dropRetryResult()
            if (action == DestructiveAction.ERASE) {
                // The key and its pending slot are gone with the erase, so what a rotation owed is too.
                rotation.reset()
                // The preference stores are process singletons holding their values in memory;
                // the files they read are now gone, so they have to be told before the state is
                // rebuilt.
                preferences.reload()
                voice.reload()
            }
            _state.value =
                _state.value
                    .let {
                        // The wipe restored the Mac transcription default and its notice.
                        if (action == DestructiveAction.ERASE) {
                            it.copy(
                                relayInput = "",
                                macTranscription = macTranscription.enabled(),
                                macNoticeVisible = !macTranscription.noticeSeen(),
                            )
                        } else {
                            it
                        }
                    }
                    .copy(relayInvalid = false, relaySaved = false)
                    .withPeer(pairedPeer())
            if (action != DestructiveAction.ERASE) return@launch
            // The erase cleared the wake-word preference, so the service holding the microphone
            // has to be stopped as well; nothing else would.
            if (wakeWordWas) _effects.trySend(SettingsEffect.WakeWordChanged(false))
            _effects.trySend(SettingsEffect.Erased)
        }
    }

    companion object {
        /** Build the screen's state holder over this app's real stores. */
        fun factory(context: Context): ViewModelProvider.Factory {
            val app = context.applicationContext
            return viewModelFactory {
                initializer {
                    SettingsViewModel(
                        preferences = AppPreferencesStore.forContext(app),
                        voice = VoicePreferencesStore.forContext(app),
                        macTranscription = MacStt.settings(app),
                        eraser = LocalDataEraser.forContext(app),
                        // The raw pairing record, not MacPeerStore.forContext: that one already
                        // substitutes the relay override, and this screen has to show the relay
                        // the Mac itself advertised so clearing the override means something.
                        pairedPeer = { MacPeerStore(File(app.filesDir, MacPeerStore.FILE_NAME)).load() },
                        about = installedAboutInfo(app),
                        // The same process-wide vault the deliverer reads, so a restored key is
                        // the one the next connect hands the Mac.
                        storeKeyBackup = VaultStoreKeyBackup(AndroidStoreKeyVault.forContext(app)),
                        keyDelivery = StoreKeyDelivery.forContext(app),
                        rotation = KeyRotation.forContext(app),
                    )
                }
            }
        }
    }
}

/**
 * The installed build's identity, read off the package manager rather than a compiled-in
 * constant, so About always reports the build it actually is.
 *
 * Arguments:
 *     context: Any context; only the package name and manager are used.
 */
fun installedAboutInfo(context: Context): AboutInfo {
    val info: PackageInfo = context.packageManager.getPackageInfo(context.packageName, 0)
    val code =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            info.longVersionCode
        } else {
            @Suppress("DEPRECATION")
            info.versionCode.toLong()
        }
    return AboutInfo(
        versionName = info.versionName.orEmpty(),
        versionCode = code,
        packageName = context.packageName,
    )
}

// The Mac is read, never held: pairing and unpairing both happen outside this state, so every
// place that shows it derives from one freshly loaded peer.
private fun SettingsUiState.withPeer(peer: MacPeer?): SettingsUiState =
    copy(
        paired = peer != null,
        macNodeId = peer?.nodeId,
        macAddresses = peer?.directAddresses ?: emptyList(),
        macRelayUrl = peer?.relayUrl,
    )
