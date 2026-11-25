// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withTimeoutOrNull
import java.util.Base64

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
 * A `409 key_mismatch` is held in [keyMismatch] and ends delivery: later calls return
 * [Outcome.KeyMismatch] without probing or sending, so a wrong key is not re-offered on every
 * readiness poll. [redeliver] (owner tapped Retry, or installed a different key) clears it and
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
 */
class StoreKeyDeliverer(
    private val vault: KeyVault,
    private val client: StoreUnlockClient,
    private val timeoutMillis: Long = DEFAULT_TIMEOUT_MS,
) {
    private val mutex = Mutex()
    private val _keyMismatch = MutableStateFlow(false)

    /** True after the Mac refused the key as a mismatch, until [redeliver] clears it. */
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
        _keyMismatch.value = false
    }

    suspend fun ensureUnlocked(): Outcome = attempt(clearMismatch = false)

    // The clear happens under the mutex so an in-flight delivery of the old key cannot flag a
    // mismatch after the owner has already moved on to a new one.
    private suspend fun attempt(clearMismatch: Boolean): Outcome =
        withTimeoutOrNull(timeoutMillis) {
            mutex.withLock {
                if (clearMismatch) _keyMismatch.value = false
                if (_keyMismatch.value) return@withLock Outcome.KeyMismatch
                when (client.readiness()) {
                    Readiness.Ready -> Outcome.AlreadyUnlocked
                    Readiness.Unavailable -> Outcome.NotLocked
                    Readiness.Locked -> deliver()
                }
            }
        } ?: Outcome.NotLocked

    private suspend fun deliver(): Outcome =
        runCatching {
            val keyB64 = Base64.getEncoder().encodeToString(vault.loadOrCreateStoreKey())
            when (client.unlock(keyB64)) {
                UnlockResult.Unlocked -> Outcome.Delivered
                UnlockResult.KeyMismatch -> {
                    _keyMismatch.value = true
                    Outcome.KeyMismatch
                }
                UnlockResult.Failed -> Outcome.Failed
            }
        }
            .onFailure { if (it is CancellationException) throw it }
            .getOrDefault(Outcome.Failed)

    private companion object {
        const val DEFAULT_TIMEOUT_MS = 15_000L
    }
}
