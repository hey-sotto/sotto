// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
@testable import SottoWorkspace
import Testing

@Suite("Transcript entry")
struct TranscriptEntryTests {
    @Test("every stored role maps to an author and back to the same wire role")
    func rolesRoundTrip() {
        for role in ["user", "assistant", "system", "tool"] {
            #expect(TranscriptAuthor(role: role).role == role)
        }
    }

    @Test("an unknown role is kept verbatim rather than dropped")
    func unknownRoleIsKept() {
        let author = TranscriptAuthor(role: "narrator")

        #expect(author == .other("narrator"))
        #expect(author.role == "narrator")
        #expect(author.isConversational == false)
        #expect(author.label == "Narrator")
    }

    @Test("only the user and assistant lines are drawn as bubbles")
    func conversationalAuthors() {
        #expect(TranscriptAuthor.user.isConversational)
        #expect(TranscriptAuthor.assistant.isConversational)
        #expect(TranscriptAuthor.system.isConversational == false)
        #expect(TranscriptAuthor.tool.isConversational == false)
    }

    @Test("a stored message renders as a settled entry keyed by its server id")
    func entryFromMessage() {
        let entry = TranscriptEntry(
            makeMessage("m1", chatID: "a", role: "assistant", content: "hello", createdAt: 5)
        )

        #expect(entry.id == "m1")
        #expect(entry.author == .assistant)
        #expect(entry.text == "hello")
        #expect(entry.isStreaming == false)
    }

    @Test("an untitled or blank-titled chat still shows a name in the list")
    func chatListTitleFallback() {
        #expect(ChatListRow.displayTitle(makeChat("a", title: nil)) == "Untitled chat")
        #expect(ChatListRow.displayTitle(makeChat("a", title: "   ")) == "Untitled chat")
        #expect(ChatListRow.displayTitle(makeChat("a", title: "Launch")) == "Launch")
    }
}
