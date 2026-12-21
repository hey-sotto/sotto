// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import android.app.Activity
import android.app.Application
import android.content.Context
import android.os.Bundle
import com.doyledit.sotto.settings.PreferenceBackend
import com.doyledit.sotto.transport.LocalSocketConnector
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.transport.SidecarHost
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob

/**
 * The process-wide Mac transcription graph: one policy, one link cache, one uploader, shared by
 * every surface through `VoiceEngines`. Built on first use against the application context.
 *
 * The upload format is PCM16 until a platform Opus encoder is wired behind
 * [MacUploadEncoderSelector] (`opus = null` here means the selector's documented fallback).
 */
object MacStt {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    @Volatile private var graph: Graph? = null

    private class Graph(
        val settings: MacTranscriptionSettings,
        val transcriber: MacTranscriber,
        val refresher: MacLinkRefresher,
    )

    private fun graph(context: Context): Graph {
        graph?.let { return it }
        return synchronized(this) { graph ?: build(context.applicationContext).also { graph = it } }
    }

    private fun build(app: Context): Graph {
        val connector = LocalSocketConnector(SidecarHost.socketPath(app))
        val peers = MacPeerStore.forContext(app)
        val stored =
            PreferenceMacTranscriptionPolicy(PreferenceBackend.forFile(app, PreferenceMacTranscriptionPolicy.FILE))
        val clock = { System.nanoTime() / NANOS_PER_MILLI }
        val link = MacLinkStatus(SidecarReadyProbe(connector, peers::load), clock)
        val uploader = MacAudioUploader(TunnelingUploadTransport(connector, peers::load), scope, clock)
        val selector = MacUploadEncoderSelector(opus = null)
        val transcriber = UploadingMacTranscriber(stored, link, uploader, selector::create, scope, clock)
        val refresher = MacLinkRefresher(link, stored, scope)
        // Turning the toggle on while the app is on screen starts probing at once.
        val settings =
            object : MacTranscriptionSettings by stored {
                override fun setEnabled(enabled: Boolean) {
                    stored.setEnabled(enabled)
                    if (enabled) refresher.poke()
                }
            }
        return Graph(settings, transcriber, refresher)
    }

    /** The transcriber every dictation capture asks for its upload. */
    fun transcriber(context: Context): MacTranscriber = graph(context).transcriber

    /** The policy gate in front of every upload. */
    fun policy(context: Context): MacTranscriptionPolicy = graph(context).settings

    /** The toggle and one-time notice the Settings screen edits; the same store as [policy]. */
    fun settings(context: Context): MacTranscriptionSettings = graph(context).settings

    /** Keep the link cache fresh while any activity of this app is started. */
    fun installRefreshOnForeground(application: Application) {
        application.registerActivityLifecycleCallbacks(
            object : Application.ActivityLifecycleCallbacks {
                private var started = 0

                override fun onActivityStarted(activity: Activity) {
                    if (started++ == 0) graph(application).refresher.start()
                }

                override fun onActivityStopped(activity: Activity) {
                    if (--started == 0) graph(application).refresher.stop()
                }

                override fun onActivityCreated(
                    activity: Activity,
                    savedInstanceState: Bundle?,
                ) = Unit

                override fun onActivityResumed(activity: Activity) = Unit

                override fun onActivityPaused(activity: Activity) = Unit

                override fun onActivitySaveInstanceState(
                    activity: Activity,
                    outState: Bundle,
                ) = Unit

                override fun onActivityDestroyed(activity: Activity) = Unit
            },
        )
    }

    private const val NANOS_PER_MILLI = 1_000_000L
}
