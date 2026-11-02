// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.bias

import com.doyledit.sotto.tools.ContactEntry
import com.doyledit.sotto.tools.ContactUse

/**
 * Picks which contacts' names the recognizer is biased toward (issue #450), from what an app
 * holding only `READ_CONTACTS` can read plus Sotto's own [ContactUse] history. It never needs
 * `READ_CALL_LOG` or `READ_SMS`.
 *
 * Only contacts with a phone number are candidates, since nothing else can be texted or called.
 * When [CAP] or fewer remain, every one is boosted. Otherwise they are ranked and capped at
 * [CAP], because boosting a whole address book makes look-alike names compete (measured in the
 * #450 investigation: 210 names cost 30 points of name accuracy, 50 stayed within 3 of 30):
 *
 * 1. starred contacts, by pinned position (pinned first, in pin order);
 * 2. then contacts with a nickname or named in a relation row;
 * 3. then contacts Sotto itself has texted or called, most used first, then most recent.
 *
 * Contacts in none of those are left out instead of filling the rest at random. They still
 * work through plain decoding, the transcript name correction and the resolver; they only lose
 * the boost.
 */
object HotwordContactSelector {
    /** The most contacts boosted at once. */
    const val CAP: Int = 50

    /**
     * The contacts to boost, in rank order.
     *
     * Arguments:
     *     contacts: The whole contact book.
     *     uses: Sotto's own text and call history, by lookup key.
     *     cap: The most contacts to return.
     */
    fun select(
        contacts: List<ContactEntry>,
        uses: Map<String, ContactUse>,
        cap: Int = CAP,
    ): List<ContactEntry> {
        val dialable = contacts.filter { it.numbers.isNotEmpty() }
        if (dialable.size <= cap) return dialable
        val starred =
            dialable
                .filter { it.starred }
                .sortedBy { if (it.pinned > 0) it.pinned else Int.MAX_VALUE }
        val named =
            dialable.filter { contact ->
                !contact.starred && (contact.namedInRelation || contact.nicknames.any(String::isNotBlank))
            }
        val ranked = (starred + named).toSet()
        val used =
            dialable
                .filter { it !in ranked && it.key.isNotEmpty() && uses[it.key] != null }
                .sortedWith(
                    compareByDescending<ContactEntry> { uses.getValue(it.key).count }
                        .thenByDescending { uses.getValue(it.key).lastUsedMillis },
                )
        return (starred + named + used).distinct().take(cap)
    }
}
