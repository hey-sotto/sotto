// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.a11y

import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.isTraversalGroup
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription

// The thin Compose side of the accessibility pass: the three things a screen reader needs from a
// layout that a visual design does not have to state. What a node is called ([readsAs]), whether
// it is a landmark to jump between ([sottoHeading], [traversalGroup]), and whether a change is
// worth interrupting for ([announces]). The words themselves live in SpokenText, which is where
// they are tested; these are the attachment points.

/**
 * Replace a subtree's semantics with one spoken phrase.
 *
 * Used where the visual composition is several nodes that mean one thing (a bubble, a status
 * row, a badge). Clearing rather than adding is deliberate: leaving the children readable would
 * make a screen reader walk the same content twice, once per fragment and once as the whole.
 *
 * Arguments:
 *     description: The phrase to speak, normally from [SpokenText].
 *     heading: True to also mark the node a heading. Passed here rather than chained with
 *         [sottoHeading] because a `semantics` block chained onto a cleared subtree falls
 *         inside the clear and is dropped.
 *     role: What kind of control the node is (a button), announced after the phrase. Set here
 *         for the same reason as [heading].
 *     state: The node's current state ("Expanded"), from [SpokenText]. Kept apart from the
 *         phrase so a screen reader announces it again when it changes.
 */
fun Modifier.readsAs(
    description: String,
    heading: Boolean = false,
    role: Role? = null,
    state: String? = null,
): Modifier =
    clearAndSetSemantics {
        contentDescription = description
        if (heading) heading()
        if (role != null) this.role = role
        if (state != null) stateDescription = state
    }

/** Hide a purely decorative node (an animation, a dot, a spacer glyph) from a screen reader. */
fun Modifier.decorative(): Modifier = clearAndSetSemantics { }

/**
 * Mark a node as a heading, so TalkBack's heading navigation can jump between the sections of a
 * long screen instead of walking every control in it.
 */
fun Modifier.sottoHeading(): Modifier = semantics { heading() }

/**
 * Announce a change to this node's content without the user having to find it.
 *
 * Arguments:
 *     description: The phrase to speak on each change.
 *     assertive: True to interrupt whatever is being spoken. Reserve it for a state the user is
 *         actively waiting on (a live transcript); anything else is polite, which queues.
 */
fun Modifier.announces(
    description: String,
    assertive: Boolean = false,
): Modifier =
    semantics {
        liveRegion = if (assertive) LiveRegionMode.Assertive else LiveRegionMode.Polite
        contentDescription = description
    }

/**
 * Group a subtree so a screen reader finishes it before moving on.
 *
 * Compose's default traversal follows layout position, so a multi-node item in a list (a reply
 * rendered as a heading, a paragraph, and a code block) is walked as loose fragments that the
 * next item can be interleaved with. Grouping states that they are one thing.
 */
fun Modifier.traversalGroup(): Modifier = semantics { isTraversalGroup = true }

/**
 * Name a control without clearing it: the control keeps its own role and click action, and a
 * screen reader says [description] in place of its visible text. Used where the visible word
 * ("Edit") is the same on every row and the spoken one must say which row it acts on.
 *
 * Arguments:
 *     description: The phrase to speak, normally from [SpokenText].
 */
fun Modifier.labelled(description: String): Modifier = semantics { contentDescription = description }
