// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import SottoWorkspace
import Testing

@Suite("Memory draft book")
struct MemoryDraftBookTests {
    @Test("dirty is measured against what was seeded, not against whitespace")
    func dirtiness() {
        var book = MemoryDraftBook()
        _ = book.open("a", stored: "Stored")

        #expect(book.isDirty("Stored") == false)
        #expect(book.isDirty("  Stored\n") == false)
        #expect(book.isDirty("Stored, edited"))
    }

    @Test("leaving a memory parks a typed draft and drops an untouched one")
    func parking() {
        var book = MemoryDraftBook()
        _ = book.open("a", stored: "A")
        book.park("A, edited", for: "a")
        #expect(book.open("a", stored: "A") == "A, edited")

        book.park("A", for: "a")

        // Reverted by hand, so there is nothing left to restore.
        #expect(book.open("a", stored: "A") == "A")
    }

    @Test("a memory the caller never opened parks nothing")
    func parkingWithNothingOpen() {
        var book = MemoryDraftBook()

        book.park("orphan text", for: nil)

        #expect(book.open("a", stored: "A") == "A")
    }

    @Test("re-seeding makes the current text the new baseline")
    func reseeding() {
        var book = MemoryDraftBook()
        _ = book.open("a", stored: "Old")

        book.reseed("New from the phone")

        #expect(book.isDirty("New from the phone") == false)
        #expect(book.isDirty("Old"))
    }

    @Test("pruning keeps only the drafts whose memory still exists")
    func pruning() {
        var book = MemoryDraftBook()
        _ = book.open("a", stored: "A")
        book.park("A, edited", for: "a")
        _ = book.open("b", stored: "B")
        book.park("B, edited", for: "b")

        book.prune(keeping: ["b"])

        #expect(book.open("a", stored: "A") == "A")
        #expect(book.open("b", stored: "B") == "B, edited")
    }

    @Test("a saved draft is dropped rather than resurrected on the way back")
    func dropping() {
        var book = MemoryDraftBook()
        _ = book.open("a", stored: "A")
        book.park("A, edited", for: "a")

        book.drop("a")

        #expect(book.open("a", stored: "A, edited") == "A, edited")
        #expect(book.isDirty("A, edited") == false)
    }
}
