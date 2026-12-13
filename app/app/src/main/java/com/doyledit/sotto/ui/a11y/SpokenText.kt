// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.a11y

import com.doyledit.sotto.diagnostics.DiagnosticsEvent
import com.doyledit.sotto.diagnostics.DiagnosticsWords
import com.doyledit.sotto.diagnostics.StageMillis
import com.doyledit.sotto.diagnostics.Summary
import com.doyledit.sotto.projects.normalizedNote
import com.doyledit.sotto.tools.control.Risk
import com.doyledit.sotto.transport.LinkStatus

/**
 * The words a screen reader says, decided in one place.
 *
 * A sighted user reads the transcript by position (right-aligned bubble means "me") and reads
 * meaning out of colour (coral means sensitive) and motion (a shimmer means thinking). None of
 * that survives into TalkBack, so every one of those cues is restated here as a phrase, and the
 * phrasing is pinned by tests rather than left to whatever the layout happens to concatenate.
 *
 * Pure functions over plain values, so they are unit-testable off-device: the Compose layer
 * only attaches the result via [readsAs] and friends in `Semantics.kt`.
 */
@Suppress("TooManyFunctions") // a phrasebook: one small pure phrase per spoken string, pinned by tests
object SpokenText {
    /**
     * Attributes the user's own turn, which is otherwise marked only by its right alignment.
     *
     * There is no matching phrase for a reply on purpose. A reply is rendered markdown, and a
     * contentDescription would have to replace the very nodes (headings, list items, code
     * blocks) that make it readable, so replies keep their own semantics and this is what
     * delimits one turn from the next.
     *
     * Arguments:
     *     content: The turn's text.
     */
    fun userTurn(content: String): String = "You said: $content"

    /** What a screen's back arrow is called. */
    const val BACK: String = "Back"

    /** What the "Think harder" toggle beside the composer is called. */
    const val THINK_HARDER: String = "Think harder"

    /** What the "Think harder" toggle announces while the next typed message will think first. */
    const val THINK_HARDER_ON: String = "On"

    /** What the "Think harder" toggle announces while it is off. */
    const val THINK_HARDER_OFF: String = "Off"

    /**
     * The activity header above a reply: the one line, and a failed count when any step failed.
     * Rows are deliberately absent so a reader hears the header only; they are reached by expanding it.
     *
     * Arguments:
     *     line: The collapsed header line.
     *     failed: How many steps failed.
     */
    fun activityHeader(
        line: String,
        failed: Int,
    ): String = "Activity: $line" + if (failed > 0) ", $failed failed" else ""

    /** What the pre-first-token placeholder says, in place of its randomly chosen word. */
    const val THINKING: String = "sotto is thinking"

    /**
     * Names the state of the link to the Mac.
     *
     * Arguments:
     *     status: The current link state.
     */
    fun linkStatus(status: LinkStatus): String =
        when (status) {
            LinkStatus.Online -> "Connected to your Mac"
            LinkStatus.Connecting -> "Connecting to your Mac"
            LinkStatus.Offline -> "Offline, reconnecting to your Mac"
        }

    /**
     * Announces the live dictation transcript, or the failure that replaced it.
     *
     * Arguments:
     *     partialText: The words recognised so far, empty before the first one.
     *     error: The capture failure, or null.
     */
    fun transcript(
        partialText: String,
        error: String?,
    ): String =
        when {
            error != null -> "Dictation failed: $error"
            partialText.isBlank() -> "Listening"
            else -> "Heard: $partialText"
        }

    /**
     * Names a tool with its risk tier, restating the tier dot as words. Only a high-risk tool is
     * also called sensitive, matching the coral dot reserved for that tier.
     *
     * Arguments:
     *     label: The tool's display name.
     *     risk: The tool's risk tier.
     */
    fun tool(
        label: String,
        risk: Risk,
    ): String =
        when (risk) {
            Risk.LOW -> "$label, low risk"
            Risk.MEDIUM -> "$label, medium risk"
            Risk.HIGH -> "$label, high risk, sensitive"
        }

    /**
     * Says what the bare tier number in the top bar refers to.
     *
     * Arguments:
     *     tier: The badge's visible text, for example "26B".
     */
    fun modelBadge(tier: String): String = "Model, $tier"

    /**
     * Reads the drawer's Voice commands row: its name and how many hidden voice chats it holds.
     * The row is a button, which the screen reader says after this.
     *
     * Arguments:
     *     count: How many hidden voice chats there are.
     */
    fun voiceCommands(count: Int): String = "Voice commands, ${chatCount(count)}"

    /**
     * Reads a project's header in the drawer: its name and how many chats it holds. Whether it
     * is open is its state ([expansion]), announced on its own.
     *
     * Arguments:
     *     name: The project's name.
     *     count: How many chats it lists.
     */
    fun projectGroup(
        name: String,
        count: Int,
    ): String = "Project $name, ${chatCount(count)}"

    /**
     * The state of something that shows or hides its contents, such as a project's chats.
     *
     * Arguments:
     *     expanded: Whether its contents are showing.
     */
    fun expansion(expanded: Boolean): String = if (expanded) "Expanded" else "Collapsed"

    private fun chatCount(count: Int): String =
        when (count) {
            0 -> "no chats"
            1 -> "1 chat"
            else -> "$count chats"
        }

    /** The diagnostics screen (issue #464). The wording is shared with the visible text. */
    object Diagnostics {
        /**
         * Reads the last-24-hours summary as sentences, in place of its card.
         *
         * Arguments:
         *     summary: The summary to read.
         */
        fun summary(summary: Summary): String {
            val drops =
                when (summary.linkDrops24h) {
                    0 -> "no link drops"
                    1 -> "1 link drop"
                    else -> "${summary.linkDrops24h} link drops"
                } + (summary.commonestFailure?.let { ", most often ${DiagnosticsWords.failure(it)}" } ?: "")
            val misses =
                when (summary.nearMisses24h) {
                    0 -> "No wake near misses"
                    1 -> "1 wake near miss"
                    else -> "${summary.nearMisses24h} wake near misses"
                }
            val turns =
                when (summary.turns24h) {
                    0 -> "No turns"
                    1 -> "1 turn"
                    else -> "${summary.turns24h} turns"
                }
            val stages =
                stageLines(summary.medianMillis, summary.slowestMillis).map { (label, median, slowest) ->
                    "Median ${label.lowercase()} ${DiagnosticsWords.spokenDuration(median)}, " +
                        "slowest ${DiagnosticsWords.spokenDuration(slowest)}."
                }
            return (listOf("Last 24 hours: $drops.", "$misses.", "$turns.") + stages).joinToString(" ")
        }

        /**
         * Reads one log row: its time, then what happened.
         *
         * Arguments:
         *     event: The event.
         *     whenText: The event's time, already formatted for the user's locale.
         */
        fun event(
            event: DiagnosticsEvent,
            whenText: String,
        ): String = "$whenText. ${DiagnosticsWords.describe(event, spoken = true)}"

        /** One summary stage that has both a median and a slowest value: label, median, slowest. */
        fun stageLines(
            median: StageMillis,
            slowest: StageMillis,
        ): List<Triple<String, Long, Long>> =
            listOfNotNull(
                stage(DiagnosticsWords.MIC_OPEN_DELAY, median.micOpenDelay, slowest.micOpenDelay),
                stage(
                    DiagnosticsWords.SPEECH_END_TO_TRANSCRIPT,
                    median.speechEndToTranscript,
                    slowest.speechEndToTranscript,
                ),
                stage(
                    DiagnosticsWords.TRANSCRIPT_TO_FIRST_REPLY,
                    median.transcriptToFirstByte,
                    slowest.transcriptToFirstByte,
                ),
                stage(
                    DiagnosticsWords.FIRST_REPLY_TO_FIRST_AUDIO,
                    median.firstByteToFirstAudio,
                    slowest.firstByteToFirstAudio,
                ),
            )

        private fun stage(
            label: String,
            median: Long?,
            slowest: Long?,
        ): Triple<String, Long, Long>? = if (median != null && slowest != null) Triple(label, median, slowest) else null
    }

    /** The words of a project screen: its notes, their groups and actions, its chats, its meter. */
    object Project {
        /** What the project screen's delete button is called. */
        const val DELETE: String = "Delete project"

        /**
         * Reads the line a new chat started inside a project shows until its first turn.
         *
         * Arguments:
         *     name: The project's name, or null when the phone does not know it yet.
         */
        fun newChatIn(name: String?): String {
            if (name == null) return "New chat in a project"
            return "New chat in project $name"
        }

        /**
         * Names the drawer button that opens a project's own screen (beside its header, which
         * only shows or hides its chats).
         *
         * Arguments:
         *     name: The project's name.
         */
        fun open(name: String): String = "Open project $name"

        /**
         * Reads one project note, which a sighted reader knows only by its teal dot.
         *
         * Arguments:
         *     content: The note's text.
         */
        fun note(content: String): String = "Note: $content"

        /**
         * Names a note's Edit or Delete button with the note's opening words, so a screen reader
         * can tell one row's action from the next. A long note is cut at a word within
         * [NOTE_ACTION_CHARS] characters and marked as cut.
         *
         * Arguments:
         *     action: The visible action, "Edit" or "Delete".
         *     content: The note's text.
         */
        fun noteAction(
            action: String,
            content: String,
        ): String {
            val text = normalizedNote(content)
            if (text.length <= NOTE_ACTION_CHARS) return "$action note: $text"
            val cut = text.take(NOTE_ACTION_CHARS)
            val atWord =
                if (text[NOTE_ACTION_CHARS].isWhitespace()) cut else cut.substringBeforeLast(' ', cut)
            return "$action note: ${atWord.trimEnd()}..."
        }

        /**
         * Reads a note group's heading: where its notes came from, how many there are, and when.
         *
         * Arguments:
         *     title: The group's heading ([com.doyledit.sotto.ui.projects.noteGroupTitle]).
         *     summary: Its count and date ([com.doyledit.sotto.ui.projects.noteGroupSummary]).
         */
        fun noteGroup(
            title: String,
            summary: String,
        ): String = "Notes from $title, $summary"

        /**
         * What double-tapping a note group's heading does: TalkBack says "Double tap to open the
         * chat" after the heading.
         */
        const val OPEN_CHAT: String = "open the chat"

        /**
         * Reads a chat on a project screen with its tag: a shared chat feeds the project's notes, a
         * private one is only filed there.
         *
         * Arguments:
         *     title: The chat's title.
         *     shared: Whether it is shared.
         */
        fun chat(
            title: String,
            shared: Boolean,
        ): String = if (shared) "$title, shared, feeds the project notes" else "$title, private"

        /**
         * Reads the notes meter once, as a sentence, in place of its bar.
         *
         * Arguments:
         *     tokensUsed: The notes block's estimated size.
         *     tokenCap: The cap it is held under.
         */
        fun notesMeter(
            tokensUsed: Int,
            tokenCap: Int,
        ): String = "Project notes use $tokensUsed of $tokenCap tokens"

        /** How many characters of a note its Edit and Delete labels carry. */
        private const val NOTE_ACTION_CHARS = 40
    }

    /**
     * Reads a short code one character at a time.
     *
     * The pairing SAS is compared against the Mac by ear, so it must be heard as its digits;
     * spoken as a number ("four hundred seventy-two thousand...") it cannot be compared at all.
     * Mirrors the Mac's `SASFormat.spelledOut`.
     *
     * Arguments:
     *     code: The code, whose whitespace is ignored.
     */
    fun spelledOut(code: String): String = code.filterNot(Char::isWhitespace).map(Char::toString).joinToString(" ")
}
