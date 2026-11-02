// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.bias

import com.doyledit.sotto.tools.ContactEntry
import com.doyledit.sotto.tools.ContactNumber
import com.doyledit.sotto.tools.ContactUse
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Which contacts are boosted (issue #450): only dialable ones, all of them up to 50, otherwise
 * starred (by pin), then nickname or relation, then Sotto's own history, capped at 50.
 */
class HotwordContactSelectorTest {
    private fun contact(
        name: String,
        key: String = name,
        nickname: String? = null,
        relation: Boolean = false,
    ) = ContactEntry(
        displayName = name,
        nicknames = listOfNotNull(nickname),
        numbers = listOf(ContactNumber("4155550100", "mobile")),
        key = key,
        namedInRelation = relation,
    )

    private fun starred(
        name: String,
        pinned: Int = 0,
    ) = contact(name).copy(starred = true, pinned = pinned)

    private fun filler(count: Int) = (1..count).map { contact("Person $it") }

    private fun names(selected: List<ContactEntry>) = selected.map { it.displayName }

    @Test
    fun aSmallBookIsBoostedWhole() {
        val book = filler(50)

        assertEquals(book, HotwordContactSelector.select(book, emptyMap()))
    }

    @Test
    fun aContactWithNoNumberIsNeverBoosted() {
        val book = listOf(contact("Mom"), ContactEntry("Email Only"))

        assertEquals(listOf("Mom"), names(HotwordContactSelector.select(book, emptyMap())))
    }

    @Test
    fun aLargeBookIsRankedStarredThenNamedThenUsed() {
        val book =
            filler(60) +
                listOf(
                    contact("Used Twice", key = "k2"),
                    contact("Has Nickname", nickname = "Nick"),
                    starred("Starred Unpinned"),
                    contact("Used Once", key = "k1"),
                    starred("Pinned Second", pinned = 2),
                    contact("Named In Relation", relation = true),
                    starred("Pinned First", pinned = 1),
                )
        val uses = mapOf("k1" to ContactUse(1, 500), "k2" to ContactUse(2, 100))

        assertEquals(
            listOf(
                "Pinned First",
                "Pinned Second",
                "Starred Unpinned",
                "Has Nickname",
                "Named In Relation",
                "Used Twice",
                "Used Once",
            ),
            names(HotwordContactSelector.select(book, uses)),
        )
    }

    @Test
    fun equalCountsRankTheMostRecentFirst() {
        val book = filler(60) + listOf(contact("Older", key = "a"), contact("Newer", key = "b"))
        val uses = mapOf("a" to ContactUse(3, 100), "b" to ContactUse(3, 900))

        assertEquals(listOf("Newer", "Older"), names(HotwordContactSelector.select(book, uses)))
    }

    @Test
    fun theSelectionIsCappedAtFifty() {
        val book = (1..80).map { starred("Star $it") }

        val selected = HotwordContactSelector.select(book, emptyMap())

        assertEquals(HotwordContactSelector.CAP, selected.size)
        assertEquals(book.take(50), selected)
    }

    @Test
    fun aLargeBookWithNoSignalBoostsNobodyAtRandom() {
        assertTrue(HotwordContactSelector.select(filler(70), emptyMap()).isEmpty())
    }
}
