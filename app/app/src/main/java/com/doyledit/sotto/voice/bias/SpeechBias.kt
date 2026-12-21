// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.bias

import android.content.Context
import android.content.pm.PackageManager
import android.util.Log
import androidx.core.content.ContextCompat
import com.doyledit.sotto.tools.ContactHistory
import com.doyledit.sotto.tools.ContactHistoryStore
import com.doyledit.sotto.tools.ContactSource
import com.doyledit.sotto.tools.ContentResolverContactSource
import com.doyledit.sotto.tools.RecipientResolver
import com.doyledit.sotto.tools.RuntimePermissionState

/**
 * What one capture is biased toward (issue #450): the hotword phrases handed to the recognizer's
 * stream, and the name correction applied to the final transcript.
 *
 * Arguments:
 *     phrases: The hotword phrases, uppercase (see [HotwordPhrases]).
 *     corrector: The slot-only name correction over the whole contact book, or null for none.
 */
class SpeechBias(
    val phrases: List<String>,
    private val corrector: TranscriptNameCorrector? = null,
) {
    /** [phrases] in the `/`-separated form `OnlineRecognizer.createStream` takes. */
    val hotwords: String get() = HotwordPhrases.encode(phrases)

    /**
     * [raw] with its contact name corrected, or unchanged when there is no book.
     *
     * Arguments:
     *     raw: The recognizer's final text, uppercase and unpunctuated.
     */
    fun correct(raw: String): String = corrector?.correct(raw) ?: raw

    /** The name slot of an already corrected [text], or null (see [TranscriptNameCorrector.nameSlot]). */
    fun nameSlot(text: String): TranscriptNameCorrector.NameSlot? = corrector?.nameSlot(text)

    companion object {
        /** No bias at all. */
        val NONE: SpeechBias = SpeechBias(emptyList())

        /** The command phrases only, for when contacts cannot be read. */
        val COMMANDS_ONLY: SpeechBias = SpeechBias(HotwordPhrases.COMMAND_PHRASES)
    }
}

/** Where a capture gets its [SpeechBias]. Called once per capture, off the main thread. */
fun interface SpeechBiasSource {
    /** The bias for the capture that is starting. Blocking: it may read the contact book. */
    fun current(): SpeechBias

    companion object {
        /** A source that never biases. */
        val NONE: SpeechBiasSource = SpeechBiasSource { SpeechBias.NONE }
    }
}

/**
 * The bias for one capture from this source. A capture that only wants a yes or no
 * ([contactBias] false) gets [SpeechBias.NONE] without the source being asked, so it reads no
 * contact book. Any failure in the source also means no bias, never no dictation.
 *
 * Arguments:
 *     contactBias: Whether the capture is biased toward commands and contact names.
 */
fun SpeechBiasSource.forCapture(contactBias: Boolean): SpeechBias =
    if (!contactBias) {
        SpeechBias.NONE
    } else {
        runCatching { current() }
            .onFailure { Log.w("SottoSpeechBias", "speech bias unavailable", it) }
            .getOrDefault(SpeechBias.NONE)
    }

/**
 * The device [SpeechBiasSource]: rebuilt for every capture, so a contact added or starred since
 * the last one counts at once with no model reload. With `READ_CONTACTS` it boosts the command
 * phrases plus the names of up to [HotwordContactSelector.CAP] selected contacts and corrects
 * against the whole book; without it, or when the book cannot be read, the command phrases only.
 *
 * Arguments:
 *     contacts: The contact book.
 *     history: sotto's own text and call history, which ranks contacts.
 *     permissions: Used to check `READ_CONTACTS` before the book is touched.
 */
class ContactSpeechBiasSource(
    private val contacts: ContactSource,
    private val history: ContactHistory,
    private val permissions: RuntimePermissionState,
) : SpeechBiasSource {
    override fun current(): SpeechBias {
        val started = System.nanoTime()
        // A revoked grant or a provider failure must never cost the owner dictation itself.
        val book =
            if (permissions.isGranted(RecipientResolver.READ_CONTACTS_PERMISSION)) {
                runCatching { contacts.all() }.getOrNull()
            } else {
                null
            }
        if (book == null) return SpeechBias.COMMANDS_ONLY
        val selected = HotwordContactSelector.select(book, runCatching { history.uses() }.getOrDefault(emptyMap()))
        val bias = SpeechBias(HotwordPhrases.build(selected), TranscriptNameCorrector(book))
        // How long the per-capture contact read takes on a real book, for the on-device pass.
        // Counts and a duration only: never a name.
        val millis = (System.nanoTime() - started) / NANOS_PER_MILLI
        Log.i(TAG, "speech bias built in ${millis}ms: ${book.size} contacts, ${selected.size} boosted")
        return bias
    }

    companion object {
        private const val TAG = "SottoSpeechBias"
        private const val NANOS_PER_MILLI = 1_000_000L

        /** The source over this app's contact book and history. */
        fun forContext(context: Context): ContactSpeechBiasSource {
            val app = context.applicationContext
            return ContactSpeechBiasSource(
                contacts = ContentResolverContactSource(app),
                history = ContactHistoryStore.forContext(app),
                permissions = { permission ->
                    ContextCompat.checkSelfPermission(app, permission) == PackageManager.PERMISSION_GRANTED
                },
            )
        }
    }
}
