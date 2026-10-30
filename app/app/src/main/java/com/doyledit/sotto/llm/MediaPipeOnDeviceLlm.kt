// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.llm

import android.content.Context
import android.util.Log
import com.google.mediapipe.tasks.genai.llminference.LlmInference
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.buffer
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.flow.emitAll
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.io.File

/**
 * The production [OnDeviceLlm]: Gemma 4 E4B executed on the phone through MediaPipe's LLM
 * Inference runtime, so a turn is answered with zero network when the Mac cannot be
 * reached (docs/specs/agent-loop.md section 5, the phone's offline model).
 *
 * The engine is expensive to build (it maps a multi-gigabyte bundle), so it is created on
 * the first turn and kept resident for the life of the process. That is a deliberate
 * memory-for-latency trade: releasing it between turns would put a multi-second load in
 * front of every off-network reply. Use [forContext] rather than constructing per screen,
 * so a recreated ViewModel cannot map a second copy. An explicit unload belongs with the
 * model-management surface (#226), which is also where the download lands.
 *
 * Generation is serialized behind a mutex because the runtime holds one session and
 * rejects a concurrent request; a barge-in cancels the collector, which cancels the
 * in-flight future through [awaitClose]. The future is observed as well as the progress
 * callback, so a failure the runtime reports asynchronously (rather than through the
 * callback) ends the flow instead of wedging it, and with it the mutex.
 *
 * Everything testable about the fallback lives elsewhere ([GemmaPrompt], [EdgeModel],
 * [TurnMarkerFilter], and the chat clients). This class is the untestable edge, kept
 * deliberately thin, in the same shape as the on-device speech engines.
 *
 * `LlmInference` carries a blanket `@Deprecated` as Google moves the runtime toward
 * LiteRT-LM, but no replacement ships in `tasks-genai` (0.10.35) and LiteRT-LM is not
 * published to Google Maven, so it stays the entry point until one is. The seam above
 * means swapping runtimes later touches only this file.
 *
 * @property appContext the application context the runtime is built against.
 * @property filesDir the directory the model bundle is installed under.
 * @property tag the edge model tag to load.
 */
@Suppress("DEPRECATION")
class MediaPipeOnDeviceLlm(
    private val appContext: Context,
    private val filesDir: File = appContext.filesDir,
    private val tag: String = EdgeModel.DEFAULT_TAG,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
) : OnDeviceLlm {
    private val mutex = Mutex()

    @Volatile private var engine: LlmInference? = null

    override fun isReady(): Boolean = EdgeModel.isInstalled(filesDir, tag)

    override fun generate(prompt: String): Flow<String> =
        flow {
            // One turn at a time: the runtime keeps a single session, and a second request
            // while one is in flight is an error rather than a queue.
            mutex.withLock { emitAll(generateOnce(prompt)) }
        }.flowOn(ioDispatcher)

    private fun generateOnce(prompt: String): Flow<String> =
        // Unbounded, because the progress callback runs on a native thread that cannot
        // suspend: a bounded buffer would silently drop generated text under back pressure.
        callbackFlow {
            val inference = engine ?: build().also { engine = it }
            val future =
                inference.generateResponseAsync(prompt) { partial, done ->
                    if (!partial.isNullOrEmpty()) trySend(partial)
                    if (done) this@callbackFlow.close()
                }
            // The callback is not the only way a turn can end: a runtime failure resolves
            // the future without ever reporting done, which would otherwise hang the flow
            // (and hold the mutex) forever.
            future.addListener({
                runCatching { future.get() }
                    .onFailure { failure -> this@callbackFlow.close(failure) }
                    .onSuccess { this@callbackFlow.close() }
            }, Runnable::run)
            awaitClose { future.cancel(true) }
        }.buffer(Channel.UNLIMITED)

    private fun build(): LlmInference {
        val bundle = EdgeModel.bundle(filesDir, tag)
        Log.i(TAG, "loading edge model from ${bundle.absolutePath}")
        val options =
            LlmInference.LlmInferenceOptions
                .builder()
                .setModelPath(bundle.absolutePath)
                .setMaxTokens(MAX_TOKENS)
                .build()
        return LlmInference.createFromOptions(appContext, options)
    }

    companion object {
        private const val TAG = "SottoEdgeLlm"

        /**
         * Prompt plus reply, in tokens. [GemmaPrompt.DEFAULT_MAX_CHARS] is 6000, which is
         * about 3000 tokens even at a pessimistic two characters per token, so a
         * full-budget prompt still leaves room to answer rather than being rejected as too
         * long. The two budgets have to be read together; changing one means checking the
         * other.
         */
        private const val MAX_TOKENS = 4096

        @Volatile private var instance: MediaPipeOnDeviceLlm? = null

        /**
         * The process-wide runtime. One engine per process: a second would map the bundle
         * twice, and the phone cannot afford that.
         *
         * @param context any context; the application context is retained.
         * @return the shared runtime.
         */
        fun forContext(context: Context): MediaPipeOnDeviceLlm =
            instance ?: synchronized(this) {
                instance ?: MediaPipeOnDeviceLlm(context.applicationContext).also { instance = it }
            }
    }
}
