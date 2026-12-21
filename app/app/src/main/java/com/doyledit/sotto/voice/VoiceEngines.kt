// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import android.content.Context
import com.doyledit.sotto.voice.bias.ContactSpeechBiasSource
import com.doyledit.sotto.voice.macstt.MacStt

/**
 * The process-wide warm speech engine (issue #388 follow-up). Loading the streaming STT model is
 * the gap between spotting "Hey sotto" and being able to hear the user: a cold
 * [OnDeviceDictation] built per invocation spends seconds loading the zipformer before the mic is
 * useful. Holding one warm instance for the process closes that gap: every surface that dictates
 * (the in-app voice mode, the composer, and the background wake overlay) shares it, and the
 * hotword service pre-warms it while it listens, so a spotted wake meets an already-loaded model.
 *
 * The instance is deliberately never closed: it is the same engine the always-on wake path wants
 * ready at all times, so tying its lifetime to any one screen (which would reload it on the next
 * entry) defeats the point. It holds no microphone at rest, only the loaded model; capture opens
 * and closes the recorder per turn. TTS is not shared here, it is owned per surface and released
 * on teardown, because the ~330 MB voice is only needed once a reply is in flight and would cost
 * far more to hold warm than it saves.
 */
object VoiceEngines {
    @Volatile
    private var dictation: OnDeviceDictation? = null

    @Volatile
    private var ownership: DictationOwnership? = null

    /** The shared warm recognizer, built on first use against the application context. */
    fun dictation(context: Context): OnDeviceDictation {
        dictation?.let { return it }
        return synchronized(this) {
            dictation
                ?: OnDeviceDictation(
                    context.applicationContext,
                    ContactSpeechBiasSource.forContext(context),
                    MacStt.transcriber(context),
                ).also { dictation = it }
        }
    }

    /**
     * The arbiter that gives one voice surface at a time the shared recognizer (issue #440). Every
     * surface that runs a voice loop reaches [dictation] through it.
     */
    fun ownership(context: Context): DictationOwnership {
        ownership?.let { return it }
        val engine = dictation(context)
        return synchronized(this) { ownership ?: DictationOwnership(engine).also { ownership = it } }
    }

    /**
     * Start loading the recognizer now if it is not already warm, so a later dictation is
     * instant. Called by the hotword service on start, so a spotted wake does not wait on a cold
     * model. A no-op once the engine exists.
     *
     * Arguments:
     *     context: Any context; the application context is retained.
     */
    fun prewarm(context: Context) {
        dictation(context)
    }
}
