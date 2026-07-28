// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.assist

import android.content.Intent
import android.os.RemoteException
import android.speech.RecognitionService
import android.speech.SpeechRecognizer
import android.util.Log

/**
 * The recognition service the assistant descriptor has to name (issue #289). Android's
 * `<voice-interaction-service>` metadata requires a `recognitionService` in the same package
 * before it will accept the app as an interaction service, so this component exists to satisfy
 * that contract, not to serve system-wide dictation.
 *
 * Sotto's speech recognition is deliberately in-app: [com.doyledit.sotto.voice.OnDeviceDictation]
 * owns the microphone inside voice mode and the composer, streaming sherpa-onnx locally. Exposing
 * that engine to other apps through [SpeechRecognizer] is a separate piece of work (it means
 * running the recognizer for a caller, with that caller's expectations about partials, timeouts,
 * and the microphone), so every request here is declined immediately with
 * [SpeechRecognizer.ERROR_CLIENT] rather than left hanging. Nothing in Sotto's own voice path
 * goes through this service, so declining costs the app nothing.
 */
class SottoRecognitionService : RecognitionService() {
    override fun onStartListening(
        recognizerIntent: Intent?,
        listener: Callback?,
    ) {
        Log.i(TAG, "declining a system recognition request: Sotto recognizes in-app only")
        listener.declineRequest()
    }

    override fun onStopListening(listener: Callback?) = Unit

    override fun onCancel(listener: Callback?) = Unit

    /** Report the decline, swallowing a dead client: the caller is gone, which is not our error. */
    private fun Callback?.declineRequest() {
        try {
            this?.error(SpeechRecognizer.ERROR_CLIENT)
        } catch (error: RemoteException) {
            Log.w(TAG, "recognition client went away", error)
        }
    }

    private companion object {
        const val TAG = "SottoRecognition"
    }
}
