// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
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

    /**
     * The Mac rotated, but this phone could not switch to the new key. The new key is still kept
     * as the pending key, and the next unlock or Settings visit settles it.
     */
    data object PromoteFailed : RotationOutcome

    /** An unfinished rotation was made for a different Mac than the paired one. */
    data object OtherMacPending : RotationOutcome

    /**
     * The last rotation's new key is not backed up yet (or the Mac was not yet told to drop its
     * old-key copy). A second rotation would replace that copy, the only data the owner's existing
     * backup can still open. Nothing was sent.
     */
    data object BackupOwed : RotationOutcome

    /**
     * The last rotation's new key is backed up, but the Mac that rotated has not yet been told to
     * drop its old-key copy. Nothing was sent.
     */
    data object ConfirmOwed : RotationOutcome
}

/**
 * The rotation section's state.
 *
 * Arguments:
 *     inFlight: A rotation or its confirm is running.
 *     outcome: How the last attempt ended, or null before one.
 *     unresolved: A pending key exists beside the active one, or the slot could not be read (then
 *         [keyStoreUnreadable] is set too, and nothing is probed or sent).
 *     keyStoreUnreadable: The phone's key store faulted when the pending slot was read.
 *     backupOwed: The new key is active but not yet backed up.
 *     confirmOwed: The Mac has not yet been told to delete its old-key copy.
 *     copyNotDeleted: The Mac could not delete its old-key copy; the owner must remove it by hand.
 *     finishing: A confirm (with its retries) or the settling of a pending key is running.
 */
data class RotationStatus(
    val inFlight: Boolean = false,
    val outcome: RotationOutcome? = null,
    val unresolved: Boolean = false,
    val keyStoreUnreadable: Boolean = false,
    val backupOwed: Boolean = false,
    val confirmOwed: Boolean = false,
    val copyNotDeleted: Boolean = false,
    val finishing: Boolean = false,
) {
    /**
     * Whether erase, unpair and restore wait: only while the request or the promotion runs. An
     * unresolved or finishing rotation does not block them (a Mac that never answers would trap
     * the owner); they wait on the delivery lock instead.
     */
    val destructiveBlocked: Boolean get() = inFlight

    /**
     * Whether a new rotation may start (the #372 hold aside): nothing running, and the last
     * rotation's new key backed up and its confirm sent, so the Mac's old-key copy is never replaced
     * before the owner holds a backup that opens the live store.
     */
    val rotateAllowed: Boolean get() = !inFlight && !finishing && !backupOwed && !confirmOwed
}

/**
 * Rotates the Mac's store key from the phone (issue #468).
 *
 * The active key is never overwritten before the Mac says it rotated. The new key is generated
 * as a pending key ([KeyVault.beginRotation]), the Mac re-encrypts under it, and only a 200 with
 * the documented body makes it active ([KeyVault.promotePending]). Only the answers the contract
 * calls "nothing changed" discard the pending key. Anything else is unknown (the Mac may have
 * committed), so the pending key is kept and a probe settles it: the next unlock
 * ([StoreKeyDeliverer]), or [settlePending] on a Mac that stays unlocked.
 *
 * The call runs in [scope], which outlives any screen, so leaving Settings can never drop the
 * Mac's answer. Once promoted, the owner must back the new key up, and only then is the Mac told
 * to delete its old-key copy of the database ([confirmMayBeSent]), retried with backoff and again
 * on the next start while the persisted flag says it is owed.
 *
 * Arguments:
 *     vault: The phone's key holder, with its pending slot.
 *     client: The rotate and confirm calls.
 *     readiness: Whether the Mac is up and unlocked.
 *     deliverer: Shared with chat: its mismatch hold blocks a rotation, and its lock keeps a
 *         delivery from reading the key mid-rotation.
 *     state: The owed confirm and backup, persisted.
 *     paired: Whether a Mac is paired.
 *     peerId: The paired Mac's node id, or null; a pending key is scoped to the Mac it was made for.
 *     scope: Where the rotation and its follow-ups run. Process lifetime in production.
 *     confirmBackoffMs: The waits between confirm attempts; one attempt follows each.
 *     readinessTimeoutMs: The deadline for the readiness probe, so a half-open link cannot hang it.
 */
@Suppress("LongParameterList", "TooManyFunctions") // seam-injection point; one entry per owner action
class KeyRotationController(
    private val vault: KeyVault,
    private val client: StoreRotationClient,
    private val readiness: suspend () -> Readiness,
    private val deliverer: StoreKeyDeliverer,
    private val state: RotationStateStore,
    private val paired: () -> Boolean,
    private val peerId: () -> String? = { null },
    private val scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.Default),
    private val confirmBackoffMs: List<Long> = DEFAULT_BACKOFF_MS,
    private val readinessTimeoutMs: Long = DEFAULT_READINESS_TIMEOUT_MS,
) {
    private val _status = MutableStateFlow(RotationStatus().withOwed())

    /** The section's state. */
    val status: StateFlow<RotationStatus> = _status.asStateFlow()

    // One rotation, settle or confirm at a time, from tap to the last confirm attempt.
    private val running = Mutex()

    init {
        // The pending slot is read as soon as the controller exists, so `unresolved` is right
        // before the first Settings visit ever asks.
        scope.launch { refresh() }
    }

    /** Re-read the owed flags and the pending slot, after a delivery or a resume may have moved them. */
    suspend fun refresh() {
        val pending = readPending()
        _status.update { it.withPending(pending).withOwed() }
    }

    /**
     * The owner saved a backup. It settles the owed backup only when the file holds the key that
     * is active now: a file made from a key that a promotion has since replaced does not.
     *
     * Arguments:
     *     exportedKeyDigest: The digest of the key the saved file holds ([storeKeyDigest]).
     */
    suspend fun backupDone(exportedKeyDigest: String) {
        val active = runCatching { vault.peekStoreKey() }.onFailure { rethrowCancel(it) }.getOrNull() ?: return
        val matches =
            try {
                storeKeyDigest(active) == exportedKeyDigest
            } finally {
                active.fill(0)
            }
        if (!matches) return
        state.backupOwed = false
        _status.update { it.copy(backupOwed = false, confirmOwed = confirmHolds()) }
        // The backup was the condition for telling the Mac to drop its old-key copy.
        scope.launch { resumeOwedConfirm() }
    }

    /** Forget everything: an unpair or an erase. Pending-key and owed flags go with the data. */
    fun reset() {
        state.confirmOwed = false
        state.backupOwed = false
        state.pendingPeer = null
        state.owedPeer = null
        _status.value = RotationStatus()
    }

    /** Dismiss the last outcome message. */
    fun clearOutcome() {
        _status.update { it.copy(outcome = null, copyNotDeleted = false) }
    }

    /**
     * Start a rotation in [scope] and return at once. A second call while one runs is ignored.
     * The screen only observes [status]: it can leave and come back and the Mac's answer is still
     * applied.
     */
    fun startRotation() {
        if (!running.tryLock()) return
        markStarted()
        scope.launch {
            try {
                runRotation()
            } finally {
                running.unlock()
            }
        }
    }

    /** Rotate the Mac's store key and wait for it. A second call while one runs is ignored. */
    suspend fun rotate() {
        if (!running.tryLock()) return
        try {
            markStarted()
            runRotation()
        } finally {
            running.unlock()
        }
    }

    /**
     * On a start or a link coming up: tell the Mac to delete its old-key copy if an earlier attempt
     * could not and the new key is backed up.
     */
    suspend fun resumeOwedConfirm() {
        if (!state.confirmOwed || !confirmMayBeSent() || !running.tryLock()) return
        try {
            confirmWithRetries()
        } finally {
            running.unlock()
        }
    }

    /**
     * Settle a pending key against a Mac that is up and unlocked. An unlock settles it when the
     * Mac was locked; a Mac that stays unlocked never sees one, so this asks it directly. A no-op
     * with no pending key, no paired Mac, or a Mac that is not ready.
     */
    suspend fun settlePending() {
        if (!running.tryLock()) return
        try {
            val slot = readPending()
            if (slot == PendingSlot.Unreadable) _status.update { it.withPending(slot) }
            if (slot != PendingSlot.Present || !paired() || probeReadiness() != Readiness.Ready) return
            _status.update { it.copy(finishing = true) }
            val outcome = runCatchingVault { deliverer.exclusive { resolveOldPending() ?: RotationOutcome.Unresolved } }
            val shown = outcome.takeIf { it == RotationOutcome.Rotated || it == RotationOutcome.PromoteFailed }
            val pending = readPending()
            _status.update {
                it.withPending(pending).copy(
                    finishing = false,
                    outcome = shown ?: it.outcome,
                    backupOwed = state.backupOwed,
                    confirmOwed = confirmHolds(),
                )
            }
        } finally {
            _status.update { it.copy(finishing = false) }
            running.unlock()
        }
    }

    private fun markStarted() {
        _status.update { it.copy(inFlight = true, outcome = null, copyNotDeleted = false) }
    }

    private suspend fun runRotation() {
        try {
            val outcome = attemptRotation()
            val pending = readPending()
            _status.update {
                it.withPending(pending).withOwed().copy(inFlight = false, outcome = outcome)
            }
        } finally {
            _status.update { it.copy(inFlight = false) }
        }
        if (state.confirmOwed && confirmMayBeSent()) confirmWithRetries()
    }

    // The one rule for when the Mac may delete its old-key copy: once the new key is backed up. The
    // old copy is the only thing the owner's existing backup file can still open, so it stays until
    // the new key has a backup of its own. (The Mac also deletes it on the first unlock with the new
    // key.) A switch to "confirm at once" is this line.
    // And only to the Mac that rotated: another Mac cannot hold this key, and asking it would end
    // the obligation (a 409 clears the flag) while the first Mac keeps its copy.
    private fun confirmMayBeSent(): Boolean = !state.backupOwed && state.owedPeer?.let { it == peerId() } != false

    // An owed confirm holds a new rotation only while it is owed to the paired Mac. Owed to a Mac
    // this phone no longer talks to (an unpair, another Mac, or the same Mac re-paired with a new
    // node id), its old-key copy lives where this phone cannot reach, and holding forever would leave
    // Erase as the only exit. A merely offline paired Mac still holds.
    private fun confirmHolds(): Boolean = state.confirmOwed && state.owedPeer?.let { it == peerId() } != false

    // A vault fault is not "no pending key": the slot may hold one, so it fails safe as unresolved.
    private suspend fun readPending(): PendingSlot =
        runCatching {
            if (vault.peekPendingKey()?.also { it.fill(0) } != null) PendingSlot.Present else PendingSlot.Empty
        }
            .onFailure { rethrowCancel(it) }
            .getOrDefault(PendingSlot.Unreadable)

    private fun RotationStatus.withPending(slot: PendingSlot) =
        copy(unresolved = slot != PendingSlot.Empty, keyStoreUnreadable = slot == PendingSlot.Unreadable)

    private fun RotationStatus.withOwed() = copy(backupOwed = state.backupOwed, confirmOwed = confirmHolds())

    private enum class PendingSlot { Empty, Present, Unreadable }

    private suspend fun attemptRotation(): RotationOutcome =
        refusal() ?: runCatchingVault {
            deliverer.exclusive { resolveOldPending() ?: rotateUnderLock() }
        }

    private suspend fun probeReadiness(): Readiness {
        val answer = withTimeoutOrNull(readinessTimeoutMs) { readiness() }
        return answer ?: Readiness.Unavailable
    }

    // Why a rotation cannot start, or null when it can. Nothing here touches the key.
    private suspend fun refusal(): RotationOutcome? =
        when {
            !paired() -> RotationOutcome.NotPaired
            deliverer.keyMismatch.value -> RotationOutcome.MismatchHeld
            // A later rotation makes the Mac replace its old-key copy with the one it holds now. That
            // copy is the only data the owner's backup can still open until the new key has its own.
            state.backupOwed -> RotationOutcome.BackupOwed
            confirmHolds() -> RotationOutcome.ConfirmOwed
            else ->
                when (probeReadiness()) {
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

    // An earlier rotation left a pending key. Ask the Mac whether it holds it with a probe, which
    // checks the key and deletes nothing: yes, the earlier rotation did commit; no, it never did.
    // The Mac's old-key copy must outlive this (it is the only thing the owner's existing backup can
    // still open), so a verified key is promoted with the confirm owed, and the real confirm goes
    // out only once the new key is backed up. Null means resolved by discarding, so a new rotation
    // may go ahead.
    @Suppress("ReturnCount")
    private suspend fun resolveOldPending(): RotationOutcome? {
        val pending = vault.peekPendingKey() ?: return null
        val pendingB64 = encode(pending)
        // A key made for another Mac is neither proved to this one nor discarded by it.
        if (state.pendingPeer?.let { it != peerId() } == true) return RotationOutcome.OtherMacPending
        return when (client.probe(pendingB64)) {
            ProbeResult.Verified -> promote(confirm = true)
            ProbeResult.KeyMismatch -> {
                withContext(NonCancellable) { vault.discardPending() }
                null
            }
            ProbeResult.Unknown -> RotationOutcome.Unresolved
        }
    }

    private suspend fun rotateUnderLock(): RotationOutcome {
        val old = vault.peekStoreKey() ?: return RotationOutcome.VaultFailed
        val oldB64 = encode(old)
        state.pendingPeer = peerId()
        val pending = vault.beginRotation()
        val newB64 = encode(pending)
        val result = client.rotate(oldB64, newB64)
        return when (result) {
            RotateResult.Rotated -> promote(confirm = true)
            RotateResult.Unknown -> RotationOutcome.Unresolved
            else -> {
                withContext(NonCancellable) { vault.discardPending() }
                definite(result)
            }
        }
    }

    // The Mac holds the new key, so finishing the promotion cannot be abandoned: a cancel would
    // strand a rotated Mac behind an unpromoted pending key. Both owed flags are written (and
    // flushed) before the rename, so a kill after it leaves at worst a needless nag. A failure here
    // is not "nothing changed": the Mac moved on, and the pending key stays for a probe to settle.
    @Suppress("TooGenericExceptionCaught") // any vault or preference fault leaves the pending key in place
    private suspend fun promote(confirm: Boolean): RotationOutcome =
        withContext(NonCancellable) {
            try {
                state.owePromotion(confirm)
                vault.promotePending()
                RotationOutcome.Rotated
            } catch (_: Exception) {
                RotationOutcome.PromoteFailed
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

    // The first attempt is immediate; each later one follows a backoff wait. The status shows the
    // wait, so the button does not look live while a tap would be dropped.
    private suspend fun confirmWithRetries() {
        _status.update { it.copy(finishing = true) }
        try {
            for (wait in listOf(0L) + confirmBackoffMs) {
                if (wait > 0) delay(wait)
                if (!confirmOnce()) break
            }
        } finally {
            _status.update { it.copy(finishing = false) }
        }
    }

    // One confirm attempt. True means "try again": the Mac was busy or unreachable. A refusal that
    // repeating cannot change (the Mac cannot read the key, an unknown 4xx) ends the retries.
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
        if (!retry) {
            state.confirmOwed = false
            _status.update { it.copy(confirmOwed = false) }
        }
        if (answer == ConfirmResult.CopyNotDeleted) _status.update { it.copy(copyNotDeleted = true) }
        return retry
    }

    private fun rethrowCancel(failure: Throwable) {
        if (failure is CancellationException) throw failure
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

        /** How long a readiness probe may take before the Mac counts as unreachable. */
        const val DEFAULT_READINESS_TIMEOUT_MS = 15_000L
    }
}
