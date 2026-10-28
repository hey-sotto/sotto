// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import java.security.SecureRandom
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.SecretKeyFactory
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.PBEKeySpec
import javax.crypto.spec.SecretKeySpec

/** Why a backup file could not be turned back into the store key. */
enum class RestoreFailure {
    /** The text is not a Sotto store-key backup at all (wrong shape, unreadable fields). */
    NOT_A_BACKUP,

    /** A backup written by a newer Sotto than this one, so its layout is unknown. */
    UNSUPPORTED_VERSION,

    /** Authentication failed: the passphrase is wrong, or the file was altered. */
    WRONG_PASSPHRASE,

    /** The file opened but did not contain a 32-byte store key. */
    NOT_A_STORE_KEY,

    /** The key opened but could not be written into the vault. */
    NOT_INSTALLED,
}

/** The outcome of opening a backup envelope. */
sealed interface OpenedEnvelope {
    /**
     * The envelope opened and yielded a well-formed store key.
     *
     * Deliberately not a data class: [key] is a byte array, and a generated `equals` over an
     * array compares identity, which reads as a value comparison and is never what a caller
     * wants for key material. Compare the contents explicitly.
     */
    class Opened(val key: ByteArray) : OpenedEnvelope

    /**
     * The envelope did not open.
     *
     * Arguments:
     *     reason: Why, in terms the settings screen can put in front of the user.
     */
    data class Failed(val reason: RestoreFailure) : OpenedEnvelope
}

/**
 * The passphrase-sealed backup envelope for the 32-byte store-encryption key (issue #371).
 *
 * This is the only artifact of the store key that ever leaves the phone, and it lands wherever
 * the user points the Storage Access Framework, so the passphrase is the whole defense. The
 * format is a single ASCII line of six colon-separated fields:
 *
 * ```
 * sotto:storekey-backup:v1:<base64 salt>:<iterations>:<base64 nonce||ciphertext||tag>
 * ```
 *
 * A key-encryption key is derived from the passphrase with PBKDF2-HMAC-SHA256 over the random
 * salt, and the store key is sealed under it with AES-256-GCM. Three choices are load-bearing:
 *
 * - **PBKDF2, not scrypt or Argon2.** Only PBKDF2 ships in the platform JCE on every supported
 *   API level; the memory-hard alternatives would mean bundling BouncyCastle or an NDK build
 *   into the APK. The cost is spent on iterations instead ([DEFAULT_ITERATIONS]).
 * - **The whole header is GCM associated data.** The salt and the iteration count are plaintext
 *   fields a reader has to trust in order to re-derive, so binding them into the tag means an
 *   edited work factor fails authentication rather than sending the reader down a cheaper
 *   derivation. The count is also range-checked before any derivation runs, so a hostile file
 *   cannot pin the phone's CPU.
 * - **The passphrase is hex-encoded before it reaches [PBEKeySpec].** That class takes a
 *   `char[]`, and the JCE's PBE char-to-byte conversion is not specified to be UTF-8, so a
 *   non-ASCII passphrase could derive differently on another implementation. Feeding it the
 *   ASCII hex of the passphrase's UTF-8 bytes makes the derivation exact and portable.
 *
 * Arguments:
 *     iterations: The PBKDF2 work factor to seal with. Tests lower it; nothing else should.
 *     random: The source of the per-file salt and nonce.
 */
class Pbkdf2GcmEnvelope(
    private val iterations: Int = DEFAULT_ITERATIONS,
    private val random: SecureRandom = SecureRandom(),
) {
    init {
        // A work factor [open] would refuse would seal a file nobody can restore from.
        require(iterations in MIN_ITERATIONS..MAX_ITERATIONS) {
            "iterations must be in $MIN_ITERATIONS..$MAX_ITERATIONS"
        }
    }

    /**
     * Seal [key] under [passphrase], returning the one-line envelope to write to a file.
     *
     * A fresh salt and nonce are drawn per call, so backing the same key up twice produces two
     * unrelated files and no nonce is ever reused under a derived key.
     *
     * Arguments:
     *     key: The store key. Any length is sealed; [open] is what enforces 32 bytes.
     *     passphrase: The user's passphrase, in the clear only for the derivation.
     */
    fun seal(
        key: ByteArray,
        passphrase: String,
    ): String {
        val salt = ByteArray(SALT_LEN).also(random::nextBytes)
        val nonce = ByteArray(NONCE_LEN).also(random::nextBytes)
        val header = "$MAGIC:$VERSION:${ENCODER.encodeToString(salt)}:$iterations"
        val cipher = Cipher.getInstance(TRANSFORM)
        cipher.init(Cipher.ENCRYPT_MODE, derive(passphrase, salt, iterations), GCMParameterSpec(TAG_BITS, nonce))
        cipher.updateAAD(header.toByteArray(Charsets.US_ASCII))
        return "$header:${ENCODER.encodeToString(nonce + cipher.doFinal(key))}"
    }

    /**
     * Open an envelope produced by [seal].
     *
     * Every failure is reported, never thrown: the caller is a settings screen holding a file
     * the user picked, and "that is not a backup" and "that passphrase is wrong" are ordinary
     * outcomes it has to explain.
     *
     * Arguments:
     *     envelope: The file's text. Surrounding whitespace is tolerated, since a text file
     *         normally carries a trailing newline.
     *     passphrase: The passphrase the user typed.
     */
    fun open(
        envelope: String,
        passphrase: String,
    ): OpenedEnvelope =
        when (val parsed = parse(envelope.trim())) {
            is Parsed.Unreadable -> OpenedEnvelope.Failed(parsed.reason)
            is Parsed.Readable -> unseal(parsed, passphrase)
        }

    /**
     * Everything that can be decided before a single PBKDF2 round runs: the shape, the version,
     * and whether the work factor is one this phone will agree to compute for a file it did not
     * write. Doing it here is what keeps a hostile file from pinning the CPU.
     */
    private fun parse(envelope: String): Parsed {
        val fields = envelope.split(SEPARATOR)
        val salt = fields.getOrNull(SALT_FIELD)?.let(::decode)?.takeIf { it.isNotEmpty() }
        val rounds = fields.getOrNull(ROUNDS_FIELD)?.toIntOrNull()?.takeIf { it in MIN_ITERATIONS..MAX_ITERATIONS }
        val sealed = fields.getOrNull(SEALED_FIELD)?.let(::decode)?.takeIf { it.size > NONCE_LEN }
        return when {
            fields.size <= VERSION_FIELD -> Parsed.Unreadable(RestoreFailure.NOT_A_BACKUP)
            "${fields[0]}$SEPARATOR${fields[1]}" != MAGIC -> Parsed.Unreadable(RestoreFailure.NOT_A_BACKUP)
            // The version is judged before the field count: a newer format is free to add fields,
            // and it should read as "written by a newer Sotto", not as "not a backup".
            fields[VERSION_FIELD] != VERSION -> Parsed.Unreadable(RestoreFailure.UNSUPPORTED_VERSION)
            fields.size != FIELD_COUNT -> Parsed.Unreadable(RestoreFailure.NOT_A_BACKUP)
            salt == null || rounds == null || sealed == null -> Parsed.Unreadable(RestoreFailure.NOT_A_BACKUP)
            // The header is rebuilt from the file's own fields, never from this object's
            // settings, so an edited salt or work factor shows up as an authentication failure.
            else -> Parsed.Readable(salt, rounds, sealed, fields.subList(0, SEALED_FIELD).joinToString(SEPARATOR))
        }
    }

    private fun unseal(
        parsed: Parsed.Readable,
        passphrase: String,
    ): OpenedEnvelope {
        val key =
            runCatching {
                val cipher = Cipher.getInstance(TRANSFORM)
                cipher.init(
                    Cipher.DECRYPT_MODE,
                    derive(passphrase, parsed.salt, parsed.rounds),
                    GCMParameterSpec(TAG_BITS, parsed.sealed, 0, NONCE_LEN),
                )
                cipher.updateAAD(parsed.header.toByteArray(Charsets.US_ASCII))
                cipher.doFinal(parsed.sealed, NONCE_LEN, parsed.sealed.size - NONCE_LEN)
            }.getOrNull()
        return when {
            key == null -> OpenedEnvelope.Failed(RestoreFailure.WRONG_PASSPHRASE)
            key.size != STORE_KEY_LEN -> OpenedEnvelope.Failed(RestoreFailure.NOT_A_STORE_KEY)
            else -> OpenedEnvelope.Opened(key)
        }
    }

    private fun derive(
        passphrase: String,
        salt: ByteArray,
        rounds: Int,
    ): SecretKeySpec {
        // Built straight into arrays rather than through a String, so both copies of the
        // passphrase can be wiped once PBEKeySpec has taken its own.
        val utf8 = passphrase.toByteArray(Charsets.UTF_8)
        val hex = CharArray(utf8.size * 2)
        utf8.forEachIndexed { i, byte ->
            hex[2 * i] = HEX_DIGITS[(byte.toInt() shr 4) and 0xF]
            hex[2 * i + 1] = HEX_DIGITS[byte.toInt() and 0xF]
        }
        val spec =
            try {
                PBEKeySpec(hex, salt, rounds, KEK_BITS)
            } finally {
                utf8.fill(0)
                hex.fill('\u0000')
            }
        return try {
            val kek = SecretKeyFactory.getInstance(PBKDF2).generateSecret(spec).encoded
            // SecretKeySpec keeps its own copy, so this one is wiped rather than left to the GC.
            try {
                SecretKeySpec(kek, "AES")
            } finally {
                kek.fill(0)
            }
        } finally {
            spec.clearPassword()
        }
    }

    private fun decode(field: String): ByteArray? = runCatching { Base64.getDecoder().decode(field) }.getOrNull()

    /** An envelope after the checks that need no passphrase. */
    private sealed interface Parsed {
        /**
         * The text is not a v1 envelope this build can read.
         *
         * Arguments:
         *     reason: What is wrong with it.
         */
        data class Unreadable(val reason: RestoreFailure) : Parsed

        /**
         * A well-formed v1 envelope, ready for the derivation.
         *
         * Arguments:
         *     salt: The PBKDF2 salt as written in the file.
         *     rounds: The work factor as written in the file, already range-checked.
         *     sealed: `nonce || ciphertext || tag`.
         *     header: The five leading fields verbatim, which are the GCM associated data.
         */
        class Readable(
            val salt: ByteArray,
            val rounds: Int,
            val sealed: ByteArray,
            val header: String,
        ) : Parsed
    }

    companion object {
        /**
         * The PBKDF2-HMAC-SHA256 work factor, at the OWASP-recommended level. It costs about a
         * second on a phone, which is paid once per backup and once per restore.
         */
        const val DEFAULT_ITERATIONS = 600_000

        private const val MAGIC = "sotto:storekey-backup"
        private const val VERSION = "v1"
        private const val SEPARATOR = ":"
        private const val FIELD_COUNT = 6

        // The magic spans fields 0 and 1, since it carries a colon of its own.
        private const val VERSION_FIELD = 2
        private const val SALT_FIELD = 3
        private const val ROUNDS_FIELD = 4
        private const val SEALED_FIELD = 5

        private const val TRANSFORM = "AES/GCM/NoPadding"
        private const val PBKDF2 = "PBKDF2WithHmacSHA256"
        private const val SALT_LEN = 16
        private const val NONCE_LEN = 12
        private const val TAG_BITS = 128
        private const val KEK_BITS = 256
        private const val MIN_ITERATIONS = 1

        // Lowercase, as the format is defined: an uppercase digit derives a different KEK.
        private const val HEX_DIGITS = "0123456789abcdef"

        // A ceiling on what this phone will agree to compute for a file it did not write.
        private const val MAX_ITERATIONS = 5_000_000

        private val ENCODER: Base64.Encoder = Base64.getEncoder()
    }
}
