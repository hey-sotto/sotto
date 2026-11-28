// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import java.util.Base64

/** What the owner is told when the Mac refuses this phone's key, in Settings and on a chat turn. */
const val KEY_MISMATCH_MESSAGE =
    "This phone's key does not match your Mac's data. Restore your key from your backup."

/** The result of one [StoreKeyDeliverer.ensureUnlocked] attempt. */
enum class Outcome {
    /** The Mac reported ready: nothing to do, the key was not read or sent. */
    AlreadyUnlocked,

    /** The Mac was locked and the key was delivered and accepted. */
    Delivered,

    /** The Mac was unreachable or not-locked-not-ready: no delivery was attempted. */
    NotLocked,

    /** The Mac was locked but the delivery failed; a later attempt should retry. */
    Failed,

    /**
     * The Mac refused the key as not matching its data. No delivery is attempted again until
     * [StoreKeyDeliverer.redeliver] clears the state, because the same key cannot succeed.
     */
    KeyMismatch,
}

/**
 * Delivers the store key to the Mac, but only when the Mac is actually locked.
 *
 * The detect-locked-first guard is load-bearing: `POST /v1/unlock` regenerates the Mac's
 * sync epoch on every call (panic.py), which forces the phone into a full resync
 * (sync.md section 8). Delivering unconditionally on every connect would resync every
 * connect, so [ensureUnlocked] reads readiness first and touches the key only on
 * [Readiness.Locked].
 *
 * The key is base64-encoded with the standard alphabet (matching the orchestrator's
 * `_decode_session_key`), using `java.util.Base64` so this class stays free of Android
 * types and unit-testable on the JVM.
 *
 * A vault that cannot provide the key (a lost KEK, a corrupt file) is reported as
 * [Outcome.Failed] rather than thrown, so a caller firing this on link-online or from the
 * turn decorator never crashes; the store simply stays locked and turns are refused, which
 * is the honest fail-closed posture.
 *
 * There is an inherent, benign check-then-act race between the readiness probe and the
 * unlock call. If the Mac transitions from locked to ready in that window (another caller
 * unlocked it first), this delivers anyway and bumps the epoch once more; that is rare and
 * self-corrects on the next resync, and there is no atomic check-and-unlock endpoint to
 * avoid it.
 *
 * The whole probe-and-deliver is bounded by [timeoutMillis] (15 s by default): the
 * transport client has no read timeout, so a half-open link could otherwise hang the
 * deliver path, and the turn decorator awaits this inline, which would wedge a turn. On
 * timeout the store simply stays locked ([Outcome.NotLocked]).
 *
 * A `409 key_mismatch` is held in [keyMismatch], for the Mac and key that were refused, and ends
 * delivery: later calls return [Outcome.KeyMismatch] without probing or sending, so a wrong key is
 * not re-offered on every readiness poll. A different Mac or key never inherits the hold.
 * [redeliver] (owner tapped Retry, or installed a different key) clears it and
 * tries once more. The state is in memory only; a restart tries once, which is harmless since
 * a 409 bumps no epoch.
 *
 * Concurrent calls are serialized by a mutex, so the on-connect trigger and a turn's
 * decorator cannot both observe [Readiness.Locked] and each POST `/v1/unlock`, which would
 * bump the epoch twice. The second caller through the mutex re-probes and sees the Mac
 * already unlocked ([Outcome.AlreadyUnlocked]) rather than delivering again.
 *
 * Arguments:
 *     vault: The durable holder of the 32-byte store key.
 *     client: Speaks readiness and unlock to the Mac over the transport.
 *     timeoutMillis: The deadline for the whole probe-and-deliver, defaulting to 15 s.
 *     peerId: The paired Mac's node id, or null when unpaired; scopes a key-mismatch hold.
 *     owePromotion: Called, durably, just BEFORE an unresolved rotation's pending key (accepted by
 *         the Mac) is promoted, so the caller owes the confirm and the backup even if the process
 *         dies right after the rename.
 *     pendingPeer: The node id the pending key was made for, or null when unknown. A pending key made
 *         for another Mac is neither offered to this one nor discarded by its refusal.
 *
 * An unresolved rotation (a pending key beside the active one, left by a lost response) is
 * resolved here: when the Mac refuses the active key as `key_mismatch` and a pending key exists,
 * the pending key is offered once. Accepted, it is promoted. Refused too, it is discarded and the
 * ordinary mismatch is held for the active key, which is never deleted or replaced.
 */
@Suppress("TooManyFunctions") // delivery, hold bookkeeping and the pending retry share one lock
class StoreKeyDeliverer(
    private val vault: KeyVault,
    private val client: StoreUnlockClient,
    private val timeoutMillis: Long = DEFAULT_TIMEOUT_MS,
    private val peerId: () -> String? = { null },
    private val owePromotion: () -> Unit = {},
    private val pendingPeer: () -> String? = { null },
) {
    private val mutex = Mutex()
    private val _keyMismatch = MutableStateFlow(false)

    // What the Mac refused: the Mac that was dialed and a digest of the key it was offered. The
    // digest is the only trace of the key kept here, in memory, and is never logged.
    private data class Hold(val peer: String?, val keyDigest: String) {
        override fun toString(): String = "Hold(peer=$peer)"
    }

    // Written by the owner's actions (main thread) and by delivery (IO), so every write and the
    // generation check that guards it happen under [state].
    private val state = Any()

    @Volatile private var hold: Hold? = null

    // Bumped whenever a hold is cleared. A delivery captures it before it asks the Mac, and its
    // refusal is held only if no clear happened since.
    @Volatile private var generation = 0L

    private val _deliveries = MutableStateFlow(0L)

    /** Counts keys the Mac accepted, so a screen can drop a result that a delivery has outdated. */
    val deliveries: StateFlow<Long> = _deliveries.asStateFlow()

    /** True while a Mac's refusal of the current key stands, until a Retry or a change clears it. */
    val keyMismatch: StateFlow<Boolean> = _keyMismatch.asStateFlow()

    /**
     * Forget a held key mismatch and deliver again. Called when the owner taps Retry or has
     * installed a different key.
     */
    suspend fun redeliver(): Outcome = attempt(clearMismatch = true)

    /**
     * Drop a held key mismatch without delivering. For an unpair or erase: the next Mac, or a
     * freshly minted key, has not been refused by anyone.
     */
    fun forgetMismatch() {
        synchronized(state) {
            generation++
            hold = null
            _keyMismatch.value = false
        }
    }

    /**
     * Drop a held key mismatch that no longer applies, because the paired Mac or the phone's key
     * is not the one that was refused (a re-pair, a restore, an install by another path).
     *
     * Returns true when a hold was dropped. With no hold it returns at once, never queuing behind
     * a delivery.
     */
    suspend fun revalidate(): Boolean {
        if (hold == null) return false
        return mutex.withLock { dropStaleHold() }
    }

    suspend fun ensureUnlocked(): Outcome = attempt(clearMismatch = false)

    /**
     * Run [block] while no delivery can run, so a rotation reading and replacing the key cannot
     * interleave with an unlock that reads it.
     */
    suspend fun <T> exclusive(block: suspend () -> T): T = mutex.withLock { block() }

    // The clear happens under the mutex so an in-flight delivery of the old key cannot flag a
    // mismatch after the owner has already moved on to a new one.
    private suspend fun attempt(clearMismatch: Boolean): Outcome =
        withTimeoutOrNull(timeoutMillis) {
            mutex.withLock {
                if (clearMismatch) forgetMismatch()
                dropStaleHold()
                if (hold != null) return@withLock Outcome.KeyMismatch
                when (client.readiness()) {
                    Readiness.Ready -> Outcome.AlreadyUnlocked
                    Readiness.Unavailable -> Outcome.NotLocked
                    Readiness.Locked -> deliver()
                }
            }
        } ?: Outcome.NotLocked

    // A hold only stands for the Mac and key it was set for. Anything unreadable counts as
    // changed: delivery then reports the vault fault itself.
    private suspend fun dropStaleHold(): Boolean {
        val held = hold ?: return false
        val stale = identity()?.let { it == held } != true
        if (stale) forgetMismatch()
        return stale
    }

    // Reads the key without creating one: this runs on the mismatch path, which must never write
    // to the vault (an erased vault stays empty until the owner restores or the next delivery).
    private suspend fun identity(): Hold? =
        runCatching { vault.peekStoreKey()?.let { Hold(peerId(), digest(it)) } }
            .onFailure { if (it is CancellationException) throw it }
            .getOrNull()

    private fun digest(key: ByteArray): String = storeKeyDigest(key)

    private suspend fun deliver(): Outcome =
        runCatching {
            val key = vault.loadOrCreateStoreKey()
            val offered = Hold(peerId(), digest(key))
            val started = generation
            when (client.unlock(Base64.getEncoder().encodeToString(key))) {
                UnlockResult.Unlocked -> {
                    _deliveries.value++
                    Outcome.Delivered
                }
                UnlockResult.KeyMismatch -> retryWithPending() ?: holdIfCurrent(offered, started)
                UnlockResult.Failed -> Outcome.Failed
            }
        }
            .onFailure { if (it is CancellationException) throw it }
            .getOrDefault(Outcome.Failed)

    // The Mac refused the active key. With an unresolved rotation the pending key is offered once:
    // null means "fall through to the ordinary mismatch" (no pending key, or it was refused too and
    // has been discarded).
    @Suppress("ReturnCount")
    private suspend fun retryWithPending(): Outcome? {
        val pending = vault.peekPendingKey() ?: return null
        try {
            // A key made for another Mac says nothing about this one.
            if (pendingPeer()?.let { it != peerId() } == true) return null
            return when (client.unlock(Base64.getEncoder().encodeToString(pending))) {
                UnlockResult.Unlocked -> {
                    // The Mac holds the new key now. Finishing the promotion is not abandoned on a
                    // cancel or the deadline: a lost flag is a silently lost backup obligation.
                    withContext(NonCancellable) {
                        owePromotion()
                        vault.promotePending()
                    }
                    _deliveries.value++
                    Outcome.Delivered
                }
                UnlockResult.KeyMismatch -> {
                    withContext(NonCancellable) { vault.discardPending() }
                    null
                }
                UnlockResult.Failed -> Outcome.Failed
            }
        } finally {
            pending.fill(0)
        }
    }

    // The answer can land long after the call started (the deadline is 15 s). Hold it only when
    // the Mac and key it answered for are still the current ones; a re-pair, unpair, erase or
    // install meanwhile makes it news about something that is gone.
    private suspend fun holdIfCurrent(
        offered: Hold,
        started: Long,
    ): Outcome {
        val current = identity() == offered
        // The read above can suspend, so an Unpair or Erase may have cleared since: the check
        // and the write are one step under the lock that clearing takes.
        val held =
            synchronized(state) {
                (current && generation == started).also {
                    if (it) {
                        hold = offered
                        _keyMismatch.value = true
                    }
                }
            }
        return if (held) Outcome.KeyMismatch else Outcome.Failed
    }

    private companion object {
        const val DEFAULT_TIMEOUT_MS = 15_000L
    }
}
