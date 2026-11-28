// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.notify

/**
 * How loudly a channel announces itself. Kept as the app's own enum rather than the platform's
 * `NotificationManager.IMPORTANCE_*` constants so the alert model stays free of Android types
 * and runs in a plain JVM unit test; [AndroidNotifier] maps it onto the platform values.
 */
enum class AlertImportance { LOW, DEFAULT, HIGH }

/**
 * The two notification categories the phone raises (issue #301), one Android channel each so
 * the user can silence a category without silencing the assistant. The ongoing foreground-service
 * notifications (the tool link and the wake word) are separate channels owned by their services.
 *
 * Arguments:
 *     id: The Android channel id, stable across releases (changing it resets the user's choice).
 *     importance: How loudly the channel announces itself.
 */
enum class AlertChannel(
    val id: String,
    val importance: AlertImportance,
) {
    /** A device action that wants the user: a confirmation waiting, or one that failed. */
    ACTIONS("sotto_actions", AlertImportance.HIGH),

    /**
     * Something went wrong: a turn that could not finish, a link that dropped. Quiet on
     * purpose: none of it is urgent, and a Mac that dozes off must not ding the phone.
     */
    ERRORS("sotto_errors", AlertImportance.LOW),
}

/**
 * The tray slot an alert occupies. One notification id per slot, so a newer alert of the same
 * kind replaces the older one instead of stacking a pile of near-identical rows, and so
 * [AlertCenter] can clear a specific alert once it stops being true.
 *
 * The ids start above the foreground services' own (1001 for the tool link, 1002 for the wake
 * word); a collision would replace an ongoing notification with a transient one.
 *
 * Arguments:
 *     notificationId: The Android notification id this slot posts under.
 */
enum class AlertSlot(val notificationId: Int) {
    /** A high-risk device action is waiting on a confirmation. */
    ACTION_NEEDED(2002),

    /** A device action ran and failed. */
    ACTION_FAILED(2003),

    /** The last turn could not be finished. */
    TURN_FAILED(2004),

    /** The link to the Mac is down. */
    LINK_LOST(2005),

    /** The platform stopped the tool-link foreground service on its time limit. */
    LINK_PAUSED(2006),
}

/**
 * One thing worth telling the user about while they are not looking at the app (issue #301).
 *
 * Alerts are plain data: the text is built here so the policy in [AlertCenter] can compare two
 * alerts for equality (that is what de-duplicates a repeated link-loss into a single row), and
 * [AndroidNotifier] does nothing but render what it is handed.
 */
sealed interface SottoAlert {
    /** The tray slot this alert occupies. */
    val slot: AlertSlot

    /** The channel it rides. */
    val channel: AlertChannel

    /** The notification title. */
    val title: String

    /** The notification body. */
    val body: String

    /**
     * Whether the alert describes a condition that is still true rather than a moment that has
     * passed. A standing alert suppressed while the app was on screen is posted when the app
     * leaves it (the condition outlived the glance); a transient one is forgotten, because the
     * user was looking at the surface that already said it. Every standing alert has a source
     * that calls [AlertSink.resolve] when its condition ends.
     */
    val standing: Boolean get() = false

    /**
     * A high-risk device action is waiting on the confirmation card, which the user cannot see
     * because the app is backgrounded. The phone's 120 s budget is running (docs/specs/tools.md
     * section 3.8), so this is the one alert that interrupts.
     *
     * Arguments:
     *     tool: The tool about to run.
     *     prompt: The one-line summary shown on the card.
     */
    data class ActionNeeded(val tool: String, val prompt: String) : SottoAlert {
        override val slot = AlertSlot.ACTION_NEEDED
        override val channel = AlertChannel.ACTIONS
        override val title = "Sotto needs your OK"
        override val body = prompt.condensed()
        override val standing = true
    }

    /**
     * A device action ran and failed, so the thing the user asked for did not happen.
     *
     * Arguments:
     *     tool: The tool that failed.
     *     reason: The failure message from the executor.
     */
    data class ActionFailed(val tool: String, val reason: String) : SottoAlert {
        override val slot = AlertSlot.ACTION_FAILED
        override val channel = AlertChannel.ACTIONS
        override val title = "An action did not run"
        override val body = "$tool: ${reason.condensed()}"
    }

    /**
     * The last turn could not be finished (a dropped stream, an unreachable Mac).
     *
     * Arguments:
     *     reason: The human-readable failure the conversation surfaced.
     */
    data class TurnFailed(val reason: String) : SottoAlert {
        override val slot = AlertSlot.TURN_FAILED
        override val channel = AlertChannel.ERRORS
        override val title = "Sotto could not finish that reply"
        override val body = reason.condensed()
    }

    /** The link to the Mac has been down long enough to be worth saying so. */
    data object LinkLost : SottoAlert {
        override val slot = AlertSlot.LINK_LOST
        override val channel = AlertChannel.ERRORS
        override val title = "Sotto cannot reach your Mac"
        override val body = "The link dropped. Sotto keeps trying and picks up where it left off."
        override val standing = true
    }

    /**
     * The platform stopped the tool-link foreground service on its time limit, so the phone no
     * longer answers `tool.invoke` or syncs until Sotto is opened. The source ([LinkLossWatcher])
     * resolves it when the control stream opens again.
     */
    data object LinkPaused : SottoAlert {
        override val slot = AlertSlot.LINK_PAUSED
        override val channel = AlertChannel.ERRORS
        override val title = "Sotto link paused, open Sotto to reconnect"
        override val body = "Android stopped the background link to your Mac. Opening Sotto brings it back."
        override val standing = true
    }

    companion object {
        /** The longest body text an alert carries; a notification shows little more anyway. */
        const val PREVIEW_LIMIT: Int = 180
    }
}

/**
 * Collapse a message onto the single line a notification shows: runs of whitespace (including
 * the newlines a markdown reply is full of) become single spaces, and anything past
 * [SottoAlert.PREVIEW_LIMIT] is truncated with an ellipsis.
 */
private fun String.condensed(): String {
    val flattened = trim().replace(WHITESPACE_RUN, " ")
    return if (flattened.length <= SottoAlert.PREVIEW_LIMIT) {
        flattened
    } else {
        flattened.take(SottoAlert.PREVIEW_LIMIT) + "…"
    }
}

private val WHITESPACE_RUN = Regex("\\s+")
