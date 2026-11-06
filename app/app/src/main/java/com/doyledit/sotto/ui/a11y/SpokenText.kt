// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.a11y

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

    /** What the pre-first-token placeholder says, in place of its randomly chosen word. */
    const val THINKING: String = "Sotto is thinking"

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
