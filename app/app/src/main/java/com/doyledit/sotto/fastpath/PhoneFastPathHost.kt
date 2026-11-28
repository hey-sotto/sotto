// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.fastpath

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import androidx.core.content.ContextCompat
import com.doyledit.sotto.diagnostics.DiagnosticsLog
import com.doyledit.sotto.diagnostics.FastPathStep
import com.doyledit.sotto.tools.ContentResolverContactSource
import com.doyledit.sotto.tools.ToolLoop
import com.doyledit.sotto.tools.ToolOutcome
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.voice.VoiceEarcon
import com.doyledit.sotto.voice.VoicePreferencesStore
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import java.time.LocalTime

/**
 * The real phone behind the fast path: the Voice defaults toggle, the pairing store, the contact
 * book, the tool loop's runner and gate, and the success earcon. Not unit-tested (it needs a
 * device); the decision logic is tested over a fake in [FastPathCoordinatorTest].
 */
class PhoneFastPathHost(context: Context) : FastPathHost {
    private val app = context.applicationContext
    private val preferences = VoicePreferencesStore.forContext(app)
    private val peers = MacPeerStore.forContext(app)
    private val loop = ToolLoop.getInstance(app)

    // Re-read on each decision: the owner may flip the toggle between two utterances.
    override fun quickCommandsOn(): Boolean {
        preferences.reload()
        return preferences.state.value.quickCommands
    }

    // A file read and a JSON decode, so off the main thread.
    override suspend fun paired(): Boolean = withContext(Dispatchers.IO) { peers.load() != null }

    override suspend fun contactWords(): Set<String> =
        withContext(Dispatchers.IO) {
            val granted =
                ContextCompat.checkSelfPermission(app, Manifest.permission.READ_CONTACTS) ==
                    PackageManager.PERMISSION_GRANTED
            if (!granted) return@withContext emptySet()
            val names =
                runCatching { ContentResolverContactSource(app).all() }
                    .getOrDefault(emptyList())
                    .flatMap { listOf(it.displayName) + it.nicknames }
            FastPathAssets.matcher(app).contactWords(names)
        }

    override fun now(): LocalTime = LocalTime.now()

    override fun toolBlock(
        tool: String,
        projectId: String?,
    ): FastPathStep? = loop.fastPathGate.block(tool, projectId)

    override suspend fun prepare(
        tool: String,
        arguments: JsonObject,
    ): Boolean = loop.localRunner.prepare(tool, arguments)

    override suspend fun execute(
        tool: String,
        arguments: JsonObject,
    ): ToolOutcome = loop.localRunner.run(tool, arguments)

    override fun playDone() = VoiceEarcon.playDone()
}

/**
 * The matcher and replies, parsed once from the `fast-path.json` asset (the one data file the Mac
 * also reads). Parsing runs off the main thread as soon as a conversation is created, so the first
 * spoken turn does not pay for it.
 */
object FastPathAssets {
    private const val ASSET = "fast-path.json"

    @Volatile private var contract: FastPathContract? = null

    private fun contract(context: Context): FastPathContract =
        contract ?: synchronized(this) {
            contract ?: context.applicationContext.assets
                .open(ASSET)
                .use { FastPathContract.parse(it.readBytes().toString(Charsets.UTF_8)) }
                .also { contract = it }
        }

    /** The strict matcher over the shipped data file. */
    fun matcher(context: Context): FastPathMatcher = FastPathMatcher(contract(context))

    /** Parse the data file now, off the main thread. */
    fun prewarm(context: Context) {
        CoroutineScope(Dispatchers.Default).launch { runCatching { contract(context) } }
    }

    /**
     * The coordinator the conversation uses, or null when the asset cannot be read (the phone then
     * sends every turn to the Mac, as before).
     */
    fun coordinator(
        context: Context,
        log: DiagnosticsLog,
    ): FastPathCoordinator? =
        runCatching {
            prewarm(context)
            FastPathCoordinator(
                lazy { FastPathMatcher(contract(context)) },
                lazy { FastPathReplies(contract(context)) },
                PhoneFastPathHost(context),
                log,
            )
        }.getOrNull()
}
