// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.outbox

import com.doyledit.sotto.chat.ChatBinding
import com.doyledit.sotto.fastpath.FastPathReply
import com.doyledit.sotto.fastpath.FastPathToolRun
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class LocalTurnsTest {
    private fun build(
        turnId: String?,
        user: String = "hi",
        reply: FastPathReply = FastPathReply("ok", speak = true, ok = true),
        binding: ChatBinding? = null,
    ) = LocalTurns.forExchange("key", binding, true, turnId, user, reply, nowMillis = 1_500L)

    @Test
    fun aGoodTurnIdIsKeptAndTheTimeIsInSeconds() {
        val turn = build("0b6e3f9c-2c5a-4d61-9a7e-3b1f5e2d8c40")
        assertEquals("0b6e3f9c-2c5a-4d61-9a7e-3b1f5e2d8c40", turn.record.turnId)
        assertEquals(1.5, turn.record.occurredAt, 0.0)
        assertTrue(turn.wake)
    }

    @Test
    fun aMissingOrMalformedTurnIdIsReplacedWithAnAcceptableOne() {
        listOf(null, "short", "has space in it!", "a".repeat(65)).forEach {
            assertTrue(Regex("^[0-9A-Za-z-]{8,64}$").matches(build(it).record.turnId))
        }
    }

    @Test
    fun textsAndErrorCodesAreCappedToWhatTheMacAccepts() {
        val tool = FastPathToolRun("set_timer", "error", JsonObject(emptyMap()), "c".repeat(100))
        val reply = FastPathReply("r".repeat(3_000), speak = true, ok = false, tool = tool)
        val turn = build("turn-0001", user = "u".repeat(3_000), reply = reply)
        assertEquals(LocalTurns.TEXT_MAX, turn.record.user.length)
        assertEquals(LocalTurns.TEXT_MAX, turn.record.assistant.length)
        assertEquals(LocalTurns.ERROR_CODE_MAX, turn.record.tool?.errorCode?.length)
    }

    @Test
    fun theBindingTravelsAsRoutingNotInTheRecord() {
        val turn = build("turn-0001", binding = ChatBinding("c1", "p1"))
        assertEquals("c1", turn.chatId)
        assertEquals("p1", turn.projectId)
    }
}
