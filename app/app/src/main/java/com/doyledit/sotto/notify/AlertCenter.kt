// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.notify

/**
 * The system-tray seam: what [AlertCenter] does once it has decided an alert is worth showing.
 * The on-device implementation is [AndroidNotifier]; unit tests record instead of posting.
 */
interface Notifier {
    /** Show [alert] in its slot, replacing whatever that slot held. */
    fun post(alert: SottoAlert)

    /** Remove whatever occupies [slot]. */
    fun clear(slot: AlertSlot)
}

/**
 * What the app's alert sources call (the conversation, the tool loop, the confirmation bridge).
 * Kept separate from [Notifier] so a caller states what happened and the policy decides whether
 * the user hears about it, and so a component can be constructed with [None] in a unit test.
 */
interface AlertSink {
    /** Report that [alert] became true. */
    fun raise(alert: SottoAlert)

    /** Report that whatever occupied [slot] stopped being true. */
    fun resolve(slot: AlertSlot)

    /** A sink that drops everything: the default for a component wired without notifications. */
    object None : AlertSink {
        override fun raise(alert: SottoAlert) = Unit

        override fun resolve(slot: AlertSlot) = Unit
    }
}

/**
 * The policy between the app's alert sources and the system tray (issue #301). Four rules, all
 * of them about reaching the user exactly when a notification is the only thing that can:
 *
 *  - **Foreground suppression.** Nothing is posted while the app is on screen. Every alert the
 *    app raises has an on-screen equivalent already (the offline banner, the error line, the
 *    confirmation card), so a notification for it would duplicate what the user is looking at.
 *    Coming to the foreground also clears the tray, since anything still showing is now stale.
 *  - **Deferral.** A [SottoAlert.standing] alert suppressed in the foreground is remembered and
 *    posted when the app leaves the screen, because its condition is still true: a confirmation
 *    asked for by voice and then pocketed still has the phone's 120 s budget running, and a link
 *    that dropped while the user was reading is still down. A transient alert (a reply that
 *    landed, a failure the error line already showed) is forgotten instead: the user saw it.
 *  - **One row per slot.** Re-raising an alert that is already showing does nothing, so the
 *    tool loop's reconnect ladder and a retry storm cannot buzz the phone repeatedly. An alert
 *    whose text changed replaces the showing one in place.
 *  - **Resolution.** A source that learns its alert stopped being true ([resolve]) clears the
 *    row, so a link that came back does not leave "cannot reach your Mac" sitting in the shade.
 *
 * Thread safety: alerts arrive from the conversation's main-thread stream, the tool loop's
 * background scope (one coroutine per invocation), and the visibility watcher, so both the maps
 * and the [Notifier] calls run under one lock. Posting outside it would let a resolve overtake
 * the post it was meant to follow and cancel a live alert (a waiting confirmation would then
 * expire in silence). The notifier is a leaf (it talks to the platform and never calls back
 * here), so holding the lock across it cannot deadlock.
 *
 * Arguments:
 *     notifier: The tray seam that renders an alert.
 */
class AlertCenter(private val notifier: Notifier) : AlertSink {
    private val lock = Any()

    // What is true right now, whether or not it is on screen. A standing alert survives a trip
    // to the foreground so it can be re-posted on the way back out.
    private val pending = mutableMapOf<AlertSlot, SottoAlert>()

    // What this center has actually put in the tray.
    private val showing = mutableMapOf<AlertSlot, SottoAlert>()
    private var foreground = false

    override fun raise(alert: SottoAlert) =
        synchronized(lock) {
            if (foreground) {
                // Remembered only if its condition outlives the glance the user is giving it.
                if (alert.standing) pending[alert.slot] = alert
                return
            }
            if (showing[alert.slot] == alert) return
            pending[alert.slot] = alert
            showing[alert.slot] = alert
            notifier.post(alert)
        }

    override fun resolve(slot: AlertSlot) =
        synchronized(lock) {
            pending.remove(slot)
            showing.remove(slot)
            // Cleared unconditionally, not only when this center posted it: a notification
            // outlives the process that posted it, so after a restart the row is in the tray
            // while both maps are empty.
            notifier.clear(slot)
        }

    /**
     * Fold a change in whether the app is on screen. Coming to the foreground clears the tray,
     * since the user is now looking at the surface that says the same thing, and forgets every
     * transient alert. Leaving it re-posts whatever is still true.
     *
     * Arguments:
     *     foreground: Whether an activity is now started.
     */
    fun onVisibilityChanged(foreground: Boolean) =
        synchronized(lock) {
            this.foreground = foreground
            if (foreground) {
                AlertSlot.entries.forEach(notifier::clear)
                showing.clear()
                pending.entries.retainAll { it.value.standing }
            } else {
                pending.forEach { (slot, alert) ->
                    showing[slot] = alert
                    notifier.post(alert)
                }
            }
        }
}

/**
 * Turns the tool loop's per-dial results into at most one link-loss alert (issue #301). A single
 * missed dial is ordinary, so the alert waits for [threshold] consecutive failures; the wait is
 * the reconnect ladder's own, which on the production backoff (2 s doubling to 60 s) puts the
 * alert around half a minute in. That is deliberately past the moment a Mac dozes off and comes
 * straight back, so the user hears about a link that is really gone.
 *
 * Known limit: a dial that opens resets the count, so a link that connects and dies immediately,
 * over and over, never trips the threshold. It is a genuinely reachable Mac each time, which is
 * why it is treated as one, but a connection-lifetime signal would tell the two apart.
 *
 * Arguments:
 *     alerts: Where the link-loss alert goes.
 *     threshold: How many consecutive failed dials count as a lost link.
 */
class LinkLossWatcher(
    private val alerts: AlertSink,
    private val threshold: Int = DEFAULT_THRESHOLD,
) {
    private var consecutiveFailures = 0

    /**
     * Record the outcome of one dial attempt.
     *
     * Arguments:
     *     opened: Whether the control stream opened.
     */
    fun onDialResult(opened: Boolean) {
        if (opened) {
            consecutiveFailures = 0
            alerts.resolve(AlertSlot.LINK_LOST)
            // The control stream is open, so a link the platform paused is back too.
            alerts.resolve(AlertSlot.LINK_PAUSED)
            return
        }
        consecutiveFailures++
        // De-duplication in the center keeps every failure past the threshold quiet.
        if (consecutiveFailures >= threshold) alerts.raise(SottoAlert.LinkLost)
    }

    companion object {
        /** Consecutive failed dials before the link counts as lost: five, about half a minute. */
        const val DEFAULT_THRESHOLD: Int = 5
    }
}
