// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import com.doyledit.sotto.diagnostics.DeviceContextSource
import com.doyledit.sotto.diagnostics.DiagnosticsLog
import com.doyledit.sotto.diagnostics.LinkEventCollapser
import com.doyledit.sotto.diagnostics.LinkFailure
import com.doyledit.sotto.diagnostics.LinkPlane
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withTimeoutOrNull
import kotlin.coroutines.CoroutineContext

/**
 * One reachability check of the paired Mac: the seam [ProbingLinkStatusSource] turns into
 * a [LinkStatus]. The production implementation dials the Mac over the sidecar tunnel and
 * asks the orchestrator for its liveness probe; tests script the answers.
 */
fun interface LinkProbe {
    /**
     * Check whether the Mac answers right now.
     *
     * Returns:
     *     True when the Mac replied, false when it did not. Throwing is equivalent to
     *     returning false; the caller treats a transport fault as unreachable.
     */
    suspend fun reachable(): Boolean
}

/**
 * The real chat link-status source: it answers "can this phone reach the Mac right now"
 * by probing, and owns the reconnect schedule the chat plane surfaces.
 *
 * Why a probe and not the sidecar's `peer.connected` / `peer.disconnected` events
 * (docs/specs/transport.md section 2.6): those are emitted by the listener half of the
 * sidecar for an accepted connection, and the phone is the dialer, so it has none to read.
 * Even once the dialer half lands they would flap, because the chat data plane opens a
 * fresh tunnel per HTTP request (see [ApiClient]), so a per-connection event stream would
 * toggle the offline banner around every message. What the chat plane needs is peer
 * reachability, which is exactly what one probe answers.
 *
 * The schedule is built to be honest without waking the radio:
 * - Launch starts optimistic at [LinkStatus.Connecting] so the first turn is not gated on
 *   a probe that has not returned yet, then the first probe settles it.
 * - An online link is never re-polled. It costs nothing and stays [LinkStatus.Online]
 *   until something says otherwise, which is [recheck] (a failed turn, or the user's
 *   retry). That check is what turns a Mac that went to sleep into a real offline banner.
 * - An offline link is re-probed on an exponential backoff from [baseRetryDelayMillis] to
 *   [maxRetryDelayMillis], so recovery is automatic and an unreachable Mac lets the phone
 *   idle. [recheck] short-circuits the wait, which is the offline banner's retry. A wait
 *   cut short that way does not advance the ladder: the delay it skipped never elapsed,
 *   so counting it would make an impatient user's link reconnect slower, not faster.
 * - An unpaired phone is never probed and stays [LinkStatus.Connecting]. It is mid-setup,
 *   not off-network: gating the composer there would hide the "pair with your Mac" prompt
 *   the turn itself carries. Pairing is re-read on the same backoff, so a pairing done
 *   mid-session lands without a relaunch and an idle unpaired phone settles to one cheap
 *   check a minute.
 * - Every probe is bounded by [probeTimeoutMillis]. A half-open link (the tunnel opened,
 *   the far side then went silent) would otherwise block the probe forever and freeze the
 *   status on whatever it last said. Note the socket read underneath is not interruptible,
 *   so the timeout frees the schedule, not the thread; that thread unblocks when its
 *   socket does.
 *
 * Statuses are de-duplicated, so a steady link is one emission, not a stream of repeats.
 *
 * Single collector: [status] is cold, so each collector runs its own probe loop and its
 * own backoff, but [recheck] is delivered to exactly one of them (it rides one conflated
 * channel). Collect this once, from the conversation, and share it downstream if another
 * screen needs it.
 *
 * Arguments:
 *     probe: The reachability check run against the paired Mac.
 *     paired: Whether a Mac is paired at all; read per tick so pairing mid-session lands.
 *     baseRetryDelayMillis: The first pause between offline retries.
 *     maxRetryDelayMillis: The ceiling the offline backoff doubles up to.
 *     probeTimeoutMillis: The deadline one probe gets before it counts as unreachable.
 *     probeContext: The context the probe loop runs in. It reads the pairing state from
 *         disk and opens sockets, so it is kept off the collector's (main) thread.
 *     diagnostics: Where probe results go (issue #464). Failures fold into one event per streak.
 *     deviceContext: The phone state stamped on each event.
 *     clock: Wall-clock milliseconds for the events.
 */
@Suppress("LongParameterList")
class ProbingLinkStatusSource(
    private val probe: LinkProbe,
    private val paired: () -> Boolean,
    private val baseRetryDelayMillis: Long = DEFAULT_BASE_RETRY_DELAY_MILLIS,
    private val maxRetryDelayMillis: Long = DEFAULT_MAX_RETRY_DELAY_MILLIS,
    private val probeTimeoutMillis: Long = DEFAULT_PROBE_TIMEOUT_MILLIS,
    private val probeContext: CoroutineContext = Dispatchers.IO,
    diagnostics: DiagnosticsLog = DiagnosticsLog.None,
    deviceContext: DeviceContextSource = DeviceContextSource.Unknown,
    private val clock: () -> Long = System::currentTimeMillis,
) : LinkStatusSource {
    private val linkEvents = LinkEventCollapser(diagnostics, LinkPlane.PROBE, deviceContext, clock)

    // Conflated: several rechecks arriving while one probe is in flight collapse into the
    // single re-check they all want, rather than queueing a burst of dials.
    private val rechecks = Channel<Unit>(Channel.CONFLATED)

    override fun recheck() {
        rechecks.trySend(Unit)
    }

    override fun status(): Flow<LinkStatus> =
        flow {
            emit(LinkStatus.Connecting)
            var retryDelayMillis = baseRetryDelayMillis
            while (currentCoroutineContext().isActive) {
                if (!paired()) {
                    // Nothing to reach yet. Stay optimistic and look again later, so the
                    // link settles on its own once the pairing ceremony finishes.
                    awaitRecheckOrDelay(retryDelayMillis)
                    retryDelayMillis = nextRetryDelay(retryDelayMillis)
                    continue
                }
                if (probeReachable()) {
                    emit(LinkStatus.Online)
                    retryDelayMillis = baseRetryDelayMillis
                    rechecks.receive()
                } else {
                    emit(LinkStatus.Offline)
                    // Only a wait that actually elapsed earns the next rung of the ladder.
                    if (!awaitRecheckOrDelay(retryDelayMillis)) {
                        retryDelayMillis = nextRetryDelay(retryDelayMillis)
                    }
                }
            }
        }.flowOn(probeContext).distinctUntilChanged()

    /**
     * Run one probe under [probeTimeoutMillis], treating any fault or overrun as
     * unreachable. A dropped socket, a sidecar that is not up, and a Mac that never
     * answers are all the same answer to the user, and none of them may end the status
     * flow. A cancellation of the collecting scope still propagates so teardown is
     * immediate; the deadline itself does not, because [withTimeoutOrNull] absorbs it.
     */
    private suspend fun probeReachable(): Boolean {
        val startedAt = clock()
        val outcome = runCatching { withTimeoutOrNull(probeTimeoutMillis) { probe.reachable() } }
        outcome.onFailure { failure -> if (failure is CancellationException) throw failure }
        val elapsed = (clock() - startedAt).coerceAtLeast(0)
        val reached = outcome.getOrNull()
        when {
            reached == true -> linkEvents.ok(elapsed)
            outcome.isFailure -> linkEvents.failure(outcome.exceptionOrNull()!!, elapsed)
            reached == null -> linkEvents.failure(LinkFailure.TIMEOUT, durationMillis = elapsed)
            else -> linkEvents.failure(LinkFailure.OTHER, durationMillis = elapsed)
        }
        return reached == true
    }

    /**
     * Wait out [delayMillis], returning early when a [recheck] arrives.
     *
     * Returns:
     *     True when a [recheck] cut the wait short, false when the delay elapsed.
     */
    private suspend fun awaitRecheckOrDelay(delayMillis: Long): Boolean {
        val woken = withTimeoutOrNull(delayMillis) { rechecks.receive() }
        return woken != null
    }

    /** The next rung of the backoff ladder, capped at [maxRetryDelayMillis]. */
    private fun nextRetryDelay(current: Long): Long = (current * 2).coerceAtMost(maxRetryDelayMillis)

    companion object {
        /** The first pause between offline retries: 2 s. */
        const val DEFAULT_BASE_RETRY_DELAY_MILLIS: Long = 2_000L

        /** The ceiling the offline backoff doubles up to: 60 s. */
        const val DEFAULT_MAX_RETRY_DELAY_MILLIS: Long = 60_000L

        /**
         * The deadline one probe gets: 15 s, comfortably past the sidecar's own 10 s dial
         * timeout so a slow but working dial is not called offline.
         */
        const val DEFAULT_PROBE_TIMEOUT_MILLIS: Long = 15_000L
    }
}
