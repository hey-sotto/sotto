// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import java.security.MessageDigest
import java.util.Base64

/** Why a backup file could not be produced. */
enum class ExportFailure {
    /** The passphrase is shorter than [VaultStoreKeyBackup.MIN_PASSPHRASE_LEN] characters. */
    PASSPHRASE_TOO_SHORT,

    /** The passphrase and its confirmation do not match, so the file would be unopenable. */
    PASSPHRASE_MISMATCH,

    /** The vault could not produce the store key (a lost KEK, an unreadable blob). */
    KEY_UNAVAILABLE,
}

/** The outcome of a backup attempt. */
sealed interface ExportResult {
    /**
     * The key was sealed and the file's contents are ready to write.
     *
     * Arguments:
     *     envelope: The one-line envelope, safe to hand to the Storage Access Framework.
     *     keyDigest: A digest of the key the file holds ([storeKeyDigest]), so a saved file can be
     *         checked against the key that is active when the save lands.
     */
    data class Ready(val envelope: String, val keyDigest: String) : ExportResult

    /**
     * Nothing was sealed.
     *
     * Arguments:
     *     reason: Why, for the settings screen to explain.
     */
    data class Failed(val reason: ExportFailure) : ExportResult
}

/** The outcome of a restore attempt. */
sealed interface RestoreResult {
    /**
     * The key from the file is now the vault's key. The Mac gets it the next time it is locked
     * when the phone connects, since the deliverer never sends a key to an unlocked Mac.
     */
    data object Restored : RestoreResult

    /**
     * Nothing was installed.
     *
     * Arguments:
     *     reason: Why, for the settings screen to explain.
     */
    data class Failed(val reason: RestoreFailure) : RestoreResult
}

/**
 * The user-initiated backup and restore of the store-encryption key (issue #371).
 *
 * The phone is the sole durable custodian of that key: the Mac holds it in RAM only, so losing
 * the phone's copy orphans the Mac's ciphertext permanently. This is the seam that lets the key
 * survive a reinstall or a move to a new phone.
 */
interface StoreKeyBackup {
    /**
     * Seal the store key under [passphrase], returning the file contents to write.
     *
     * Arguments:
     *     passphrase: The passphrase that will be needed to restore.
     *     confirmation: The same passphrase, typed again. A mismatch is refused rather than
     *         written, because a file nobody can open is worse than no file.
     */
    suspend fun export(
        passphrase: String,
        confirmation: String,
    ): ExportResult

    /**
     * Open [envelope] with [passphrase] and install the key it holds into the vault.
     *
     * Arguments:
     *     envelope: The text of a file produced by [export].
     *     passphrase: The passphrase that file was sealed under.
     */
    suspend fun restore(
        envelope: String,
        passphrase: String,
    ): RestoreResult
}

/**
 * The [StoreKeyBackup] over a real [KeyVault] and the [Pbkdf2GcmEnvelope] format.
 *
 * Exporting reads the key through [KeyVault.loadOrCreateStoreKey], which mints it if it does not
 * exist yet. That is deliberate: the key the phone will deliver on its first connect is exactly
 * the key the user just backed up, so a backup taken before the first turn is still valid.
 *
 * Nothing here logs, and the raw key never leaves this object except sealed. The derivation runs
 * on [dispatcher] because PBKDF2 at the shipped work factor costs about a second of CPU, and the
 * caller is a ViewModel scope on the main thread.
 *
 * Arguments:
 *     vault: The phone's durable holder of the 32-byte store key.
 *     codec: The envelope format. Tests supply a cheap work factor.
 *     dispatcher: Where the key derivation runs.
 */
class VaultStoreKeyBackup(
    private val vault: KeyVault,
    private val codec: Pbkdf2GcmEnvelope = Pbkdf2GcmEnvelope(),
    private val dispatcher: CoroutineDispatcher = Dispatchers.Default,
) : StoreKeyBackup {
    override suspend fun export(
        passphrase: String,
        confirmation: String,
    ): ExportResult {
        // Checked before the key is even read: a refused attempt must not touch key material.
        val refusal =
            when {
                passphrase.length < MIN_PASSPHRASE_LEN -> ExportFailure.PASSPHRASE_TOO_SHORT
                passphrase != confirmation -> ExportFailure.PASSPHRASE_MISMATCH
                else -> null
            }
        if (refusal != null) return ExportResult.Failed(refusal)
        val key =
            runCatching { vault.loadOrCreateStoreKey() }
                .onFailure { if (it is CancellationException) throw it }
                .getOrNull()
        return if (key == null) {
            ExportResult.Failed(ExportFailure.KEY_UNAVAILABLE)
        } else {
            try {
                ExportResult.Ready(withContext(dispatcher) { codec.seal(key, passphrase) }, storeKeyDigest(key))
            } finally {
                key.fill(0)
            }
        }
    }

    override suspend fun restore(
        envelope: String,
        passphrase: String,
    ): RestoreResult =
        when (val opened = open(envelope, passphrase)) {
            is OpenedEnvelope.Failed -> RestoreResult.Failed(opened.reason)
            is OpenedEnvelope.Opened ->
                try {
                    // Once the derivation is done the install is allowed to finish and be reported:
                    // a cancel that landed after the file was replaced would otherwise swallow the
                    // news that this phone's key changed.
                    runCatching { withContext(NonCancellable) { vault.install(opened.key) } }
                        .fold({ RestoreResult.Restored }, { RestoreResult.Failed(RestoreFailure.NOT_INSTALLED) })
                } finally {
                    opened.key.fill(0)
                }
        }

    // The derivation cannot be interrupted, so a cancel that lands during it surfaces only as
    // withContext returns, and withContext then throws away the block's result. The key that
    // block opened is caught on the way out and wiped, rather than left whole in the heap.
    private suspend fun open(
        envelope: String,
        passphrase: String,
    ): OpenedEnvelope {
        var opened: OpenedEnvelope? = null
        try {
            return withContext(dispatcher) { codec.open(envelope, passphrase).also { opened = it } }
        } catch (cancelled: CancellationException) {
            (opened as? OpenedEnvelope.Opened)?.key?.fill(0)
            throw cancelled
        }
    }

    companion object {
        /**
         * The shortest passphrase this will seal a backup under.
         *
         * The file leaves the phone for wherever the user points the file picker, which may be
         * a cloud-synced folder, so the passphrase is the only thing standing between a copy of
         * that file and the Mac's whole store. Twelve characters is the floor that makes the
         * PBKDF2 work factor meaningful against an offline guess.
         */
        const val MIN_PASSPHRASE_LEN = 12
    }
}

/** A SHA-256 digest of [key], base64. Identifies a key without keeping it; never logged. */
internal fun storeKeyDigest(key: ByteArray): String {
    val hash = MessageDigest.getInstance("SHA-256").digest(key)
    return Base64.getEncoder().encodeToString(hash)
}
