// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import kotlinx.coroutines.CancellationException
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

    suspend fun ensureUnlocked(): Outcome =
        withTimeoutOrNull(timeoutMillis) {
            mutex.withLock {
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
            if (client.unlock(keyB64)) Outcome.Delivered else Outcome.Failed
        }
            .onFailure { if (it is CancellationException) throw it }
            .getOrDefault(Outcome.Failed)

    private companion object {
        const val DEFAULT_TIMEOUT_MS = 15_000L
    }
}
