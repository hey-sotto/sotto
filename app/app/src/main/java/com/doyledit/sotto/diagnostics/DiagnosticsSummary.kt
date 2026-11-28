// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

/** One value per turn stage, null when no turn in the window reached the stage. */
data class StageMillis(
    /** Mic open delay: from the wake or the tap to the microphone being open. */
    val micOpenDelay: Long?,
    val speechEndToTranscript: Long?,
    val transcriptToFirstByte: Long?,
    val firstByteToFirstAudio: Long?,
)

/** The last 24 hours of the log in a handful of numbers. */
data class Summary(
    /** Failed link events. A run of identical failures is one event, so an outage is not thousands. */
    val linkDrops24h: Int,
    val commonestFailure: LinkFailure?,
    val nearMisses24h: Int,
    val turns24h: Int,
    val medianMillis: StageMillis,
    val slowestMillis: StageMillis,
)

/** Folds the retained events into the [Summary] the diagnostics screen leads with. */
object DiagnosticsSummary {
    private const val WINDOW_MILLIS = 24 * 3_600_000L

    /**
     * Summarize the events of the 24 hours before [nowMillis].
     *
     * Arguments:
     *     events: The retained events, in any order.
     *     nowMillis: The current wall-clock time, epoch milliseconds.
     */
    fun of(
        events: List<DiagnosticsEvent>,
        nowMillis: Long,
    ): Summary {
        val recent = events.filter { it.atMillis >= nowMillis - WINDOW_MILLIS }
        val drops = recent.filterIsInstance<LinkEvent>().filter { !it.ok }
        val turns = recent.filterIsInstance<TurnEvent>()
        val commonest =
            drops
                .mapNotNull { it.failure }
                .groupingBy { it }
                .eachCount()
                // Most events first; a tie goes to the earlier enum entry, so the answer is stable.
                .entries
                .sortedWith(compareByDescending<Map.Entry<LinkFailure, Int>> { it.value }.thenBy { it.key.ordinal })
                .firstOrNull()
                ?.key
        return Summary(
            linkDrops24h = drops.size,
            commonestFailure = commonest,
            nearMisses24h = recent.count { it is WakeEvent && it.kind == WakeKind.NEAR_MISS },
            turns24h = turns.size,
            medianMillis = stages(turns, ::median),
            slowestMillis = stages(turns) { it.maxOrNull() },
        )
    }

    private fun stages(
        turns: List<TurnEvent>,
        pick: (List<Long>) -> Long?,
    ) = StageMillis(
        micOpenDelay = pick(turns.mapNotNull { it.wakeToMicOpenMillis }),
        speechEndToTranscript = pick(turns.mapNotNull { it.speechEndToTranscriptMillis }),
        transcriptToFirstByte = pick(turns.mapNotNull { it.transcriptToFirstByteMillis }),
        firstByteToFirstAudio = pick(turns.mapNotNull { it.firstByteToFirstAudioMillis }),
    )

    private fun median(values: List<Long>): Long? {
        if (values.isEmpty()) return null
        val sorted = values.sorted()
        val mid = sorted.size / 2
        return if (sorted.size % 2 == 1) sorted[mid] else (sorted[mid - 1] + sorted[mid]) / 2
    }
}
