// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.withContext
import java.util.Base64

/** How the last rotation attempt ended, for the Settings section to explain. */
sealed interface RotationOutcome {
    /** The Mac rotated, this phone promoted the new key, and the owner must back it up. */
    data object Rotated : RotationOutcome

    /**
     * The Mac rolled back (or refused the request as malformed). The old key is kept.
     *
     * Arguments:
     *     detail: The Mac's message, which names the failing column. Null when it gave none.
     */
    data class RolledBack(val detail: String?) : RotationOutcome

    /** The Mac's store is not encrypted, so there is no key to rotate. */
    data object EncryptionDisabled : RotationOutcome

    /** The Mac does not hold the key this phone has as its active key. */
    data object OldKeyRefused : RotationOutcome

    /** The Mac is busy or already rotating. Nothing changed. */
    data object TryAgain : RotationOutcome

    /** The Mac is locked. Nothing changed. */
    data object MacLocked : RotationOutcome

    /** The Mac could not be reached, so nothing was sent. */
    data object MacUnreachable : RotationOutcome

    /** No Mac is paired. */
    data object NotPaired : RotationOutcome

    /** The Mac already refused this phone's key (the #372 hold), so rotating would only fail. */
    data object MismatchHeld : RotationOutcome

    /**
     * The request went out and no answer came back, or an earlier one is still unresolved. The
     * outcome is settled the next time the Mac is unlocked.
     */
    data object Unresolved : RotationOutcome

    /** The phone's own key store failed, so nothing was sent. */
    data object VaultFailed : RotationOutcome
}

/**
 * The rotation section's state.
 *
 * Arguments:
 *     inFlight: A rotation or its confirm is running.
 *     outcome: How the last attempt ended, or null before one.
 *     unresolved: A pending key exists beside the active one.
 *     backupOwed: The new key is active but not yet backed up.
 *     copyNotDeleted: The Mac could not delete its old-key copy; the owner must remove it by hand.
 */
data class RotationStatus(
    val inFlight: Boolean = false,
    val outcome: RotationOutcome? = null,
    val unresolved: Boolean = false,
    val backupOwed: Boolean = false,
    val copyNotDeleted: Boolean = false,
)

/**
 * Rotates the Mac's store key from the phone (issue #468).
 *
 * The active key is never overwritten before the Mac says it rotated. The new key is generated
 * as a pending key ([KeyVault.beginRotation]), the Mac re-encrypts under it, and only a 200 makes
 * it active ([KeyVault.promotePending]). Every definite refusal discards the pending key. A lost
 * response is unknown (the Mac may have committed), so the pending key is kept and the next
 * unlock settles it ([StoreKeyDeliverer]). Once promoted, the owner must back the new key up, and
 * the Mac is told to delete its old-key copy of the database ([StoreRotationClient.confirm]),
 * retried with backoff and again on the next start while the persisted flag says it is owed.
 *
 * Arguments:
 *     vault: The phone's key holder, with its pending slot.
 *     client: The rotate and confirm calls.
 *     readiness: Whether the Mac is up and unlocked.
 *     deliverer: Shared with chat: its mismatch hold blocks a rotation, and its lock keeps a
 *         delivery from reading the key mid-rotation.
 *     state: The owed confirm and backup, persisted.
 *     paired: Whether a Mac is paired.
 *     confirmBackoffMs: The waits between confirm attempts; one attempt follows each.
 */
@Suppress("LongParameterList", "TooManyFunctions") // seam-injection point; one entry per owner action
class KeyRotationController(
    private val vault: KeyVault,
    private val client: StoreRotationClient,
    private val readiness: suspend () -> Readiness,
    private val deliverer: StoreKeyDeliverer,
    private val state: RotationStateStore,
    private val paired: () -> Boolean,
    private val confirmBackoffMs: List<Long> = DEFAULT_BACKOFF_MS,
) {
    private val _status = MutableStateFlow(RotationStatus(backupOwed = state.backupOwed))

    /** The section's state. */
    val status: StateFlow<RotationStatus> = _status.asStateFlow()

    // One rotation or confirm at a time, from tap to the last confirm attempt.
    private val running = Mutex()

    /** Re-read the owed flags and the pending slot, after a delivery or a resume may have moved them. */
    suspend fun refresh() {
        val unresolved = runCatching { vault.peekPendingKey()?.also { it.fill(0) } != null }.getOrDefault(false)
        _status.update { it.copy(unresolved = unresolved, backupOwed = state.backupOwed) }
    }

    /** The owner saved a backup of the new key. */
    fun backupDone() {
        state.backupOwed = false
        _status.update { it.copy(backupOwed = false) }
    }

    /** Forget everything: an unpair or an erase. Pending-key and owed flags go with the data. */
    fun reset() {
        state.confirmOwed = false
        state.backupOwed = false
        _status.value = RotationStatus()
    }

    /** Dismiss the last outcome message. */
    fun clearOutcome() {
        _status.update { it.copy(outcome = null, copyNotDeleted = false) }
    }

    /** Rotate the Mac's store key. A second call while one runs is ignored. */
    suspend fun rotate() {
        if (!running.tryLock()) return
        try {
            _status.update { it.copy(inFlight = true, outcome = null, copyNotDeleted = false) }
            val outcome = attemptRotation()
            val unresolved = runCatching { vault.peekPendingKey()?.also { it.fill(0) } != null }.getOrDefault(false)
            _status.update {
                it.copy(
                    inFlight = false,
                    outcome = outcome,
                    unresolved = unresolved,
                    backupOwed = state.backupOwed,
                )
            }
            if (state.confirmOwed) confirmWithRetries()
        } finally {
            _status.update { it.copy(inFlight = false) }
            running.unlock()
        }
    }

    /** On a start: tell the Mac to delete its old-key copy if an earlier attempt could not. */
    suspend fun resumeOwedConfirm() {
        if (!state.confirmOwed || !running.tryLock()) return
        try {
            confirmWithRetries()
        } finally {
            running.unlock()
        }
    }

    private suspend fun attemptRotation(): RotationOutcome =
        refusal() ?: runCatchingVault {
            deliverer.exclusive { resolveOldPending() ?: rotateUnderLock() }
        }

    // Why a rotation cannot start, or null when it can. Nothing here touches the key.
    private suspend fun refusal(): RotationOutcome? =
        when {
            !paired() -> RotationOutcome.NotPaired
            deliverer.keyMismatch.value -> RotationOutcome.MismatchHeld
            else ->
                when (readiness()) {
                    Readiness.Ready -> null
                    Readiness.Locked -> RotationOutcome.MacLocked
                    Readiness.Unavailable -> RotationOutcome.MacUnreachable
                }
        }

    @Suppress("TooGenericExceptionCaught") // a vault fault of any kind means "nothing was sent"
    private suspend fun runCatchingVault(block: suspend () -> RotationOutcome): RotationOutcome =
        try {
            block()
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            RotationOutcome.VaultFailed
        }

    // An earlier rotation left a pending key. Ask the Mac whether it holds it (a confirm is a
    // key-checked probe): yes, the earlier rotation did commit; no, it never did. Null means
    // resolved by discarding, so a new rotation may go ahead.
    private suspend fun resolveOldPending(): RotationOutcome? {
        val pending = vault.peekPendingKey() ?: return null
        val pendingB64 = encode(pending)
        return when (client.confirm(pendingB64)) {
            ConfirmResult.Confirmed -> {
                vault.promotePending()
                state.backupOwed = true
                RotationOutcome.Rotated
            }
            ConfirmResult.KeyMismatch -> {
                vault.discardPending()
                null
            }
            else -> RotationOutcome.Unresolved
        }
    }

    private suspend fun rotateUnderLock(): RotationOutcome {
        val old = vault.peekStoreKey() ?: return RotationOutcome.VaultFailed
        val oldB64 = encode(old)
        val pending = vault.beginRotation()
        val newB64 = encode(pending)
        val result = client.rotate(oldB64, newB64)
        return when (result) {
            RotateResult.Rotated -> {
                // Promotion is the one step that must finish once the Mac has committed, so a
                // cancel cannot strand a rotated Mac behind an unpromoted pending key.
                withContext(NonCancellable) {
                    vault.promotePending()
                    state.confirmOwed = true
                    state.backupOwed = true
                }
                RotationOutcome.Rotated
            }
            RotateResult.Unknown -> RotationOutcome.Unresolved
            else -> {
                withContext(NonCancellable) { vault.discardPending() }
                definite(result)
            }
        }
    }

    private fun definite(result: RotateResult): RotationOutcome =
        when (result) {
            RotateResult.InvalidKey -> RotationOutcome.RolledBack(null)
            is RotateResult.Failed -> RotationOutcome.RolledBack(result.detail)
            RotateResult.EncryptionDisabled -> RotationOutcome.EncryptionDisabled
            RotateResult.KeyMismatch -> RotationOutcome.OldKeyRefused
            RotateResult.RotationInProgress, RotateResult.BusyRetry -> RotationOutcome.TryAgain
            RotateResult.Locked -> RotationOutcome.MacLocked
            RotateResult.NotSent -> RotationOutcome.MacUnreachable
            RotateResult.Rotated, RotateResult.Unknown -> error("not a refusal: $result")
        }

    // The first attempt is immediate; each later one follows a backoff wait.
    private suspend fun confirmWithRetries() {
        for (wait in listOf(0L) + confirmBackoffMs) {
            if (wait > 0) delay(wait)
            if (!confirmOnce()) break
        }
    }

    // One confirm attempt. True means "try again": the Mac was busy or unreachable.
    @Suppress("TooGenericExceptionCaught") // any transport fault is a retry
    private suspend fun confirmOnce(): Boolean {
        val key = vault.peekStoreKey() ?: return false
        val answer =
            try {
                client.confirm(encode(key))
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                ConfirmResult.Failed
            }
        val retry = answer == ConfirmResult.Failed || answer == ConfirmResult.RotationInProgress
        if (!retry) state.confirmOwed = false
        if (answer == ConfirmResult.CopyNotDeleted) _status.update { it.copy(copyNotDeleted = true) }
        return retry
    }

    // The base64 of a key, wiping the raw bytes the vault handed over.
    private fun encode(key: ByteArray): String =
        try {
            Base64.getEncoder().encodeToString(key)
        } finally {
            key.fill(0)
        }

    companion object {
        /** Waits before the second, third and fourth confirm attempt. */
        val DEFAULT_BACKOFF_MS = listOf(2_000L, 5_000L, 15_000L)
    }
}
