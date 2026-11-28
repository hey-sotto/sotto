// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.outbox

import com.doyledit.sotto.chat.ChatBinding
import com.doyledit.sotto.fastpath.FastPathReply
import java.util.UUID

/** Builds the outbox record for one phone-handled exchange. */
object LocalTurns {
    /** The id format the Mac accepts (api.md 7.9). */
    private val TURN_ID = Regex("^[0-9A-Za-z-]{8,64}$")

    /** The Mac refuses a text over this many characters. */
    const val TEXT_MAX = 2_000

    /** The Mac refuses an error code over this many characters. */
    const val ERROR_CODE_MAX = 64

    /**
     * Arguments:
     *     key: The conversation key the exchange was said in.
     *     binding: The chat the conversation was bound to when it was said, or null.
     *     wake: Whether the wake overlay said it.
     *     turnId: The voice loop's turn id; a missing or malformed one is replaced, since the id only
     *         has to be unique for the Mac to store a record once.
     *     user: The punctuated transcript the chat shows.
     *     reply: What the phone answered and ran.
     *     nowMillis: Epoch milliseconds when the exchange happened.
     */
    @Suppress("LongParameterList") // one value per record field
    fun forExchange(
        key: String,
        binding: ChatBinding?,
        wake: Boolean,
        turnId: String?,
        user: String,
        reply: FastPathReply,
        nowMillis: Long,
    ): QueuedLocalTurn =
        QueuedLocalTurn(
            record =
                LocalTurnRecord(
                    turnId = turnId?.takeIf(TURN_ID::matches) ?: UUID.randomUUID().toString(),
                    occurredAt = nowMillis / MILLIS_PER_SECOND,
                    user = user.take(TEXT_MAX),
                    assistant = reply.text.take(TEXT_MAX),
                    tool =
                        reply.tool?.let {
                            LocalTurnTool(it.name, it.status, it.arguments, it.errorCode?.take(ERROR_CODE_MAX))
                        },
                ),
            key = key,
            chatId = binding?.chatId,
            projectId = binding?.projectId,
            wake = wake,
        )

    private const val MILLIS_PER_SECOND = 1_000.0
}
