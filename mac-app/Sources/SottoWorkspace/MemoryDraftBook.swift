// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// The draft bookkeeping behind the Memory pane's editor.
///
/// Memory text is injected verbatim into later, unrelated turns, so an edit that gets
/// reverted or dropped is a data loss, not a cosmetic glitch. Two rules do the work here,
/// and both are easier to state (and to test) apart from the view model:
///
/// - **Dirty is measured against what was last seeded**, not against the current stored
///   row. A row edited from another surface would otherwise make an untouched draft look
///   typed-in, so it would never be re-seeded and Save would arm itself with stale text
///   that overwrites the newer edit.
/// - **Leaving a memory parks its unsaved draft.** Clicking the wrong row, or narrowing
///   the scope filter past the open memory, must not throw away what was typed. A parked
///   draft lives only while it differs from what was seeded, so a saved or manually
///   reverted draft is never resurrected.
struct MemoryDraftBook {
    /// What the editor was last seeded with from the store.
    private(set) var seeded = ""
    /// Unsaved drafts of memories that are not open, by memory id.
    private var parked: [String: String] = [:]

    /// Whether a draft carries text that is not stored yet.
    ///
    /// Compared trimmed on both sides, because that is what a save would send: a trailing
    /// newline is not a change worth offering to write.
    func isDirty(_ draft: String) -> Bool {
        MemoryDraftBook.trimmed(draft) != MemoryDraftBook.trimmed(seeded)
    }

    /// Parks the outgoing memory's draft, or drops it when nothing was typed.
    ///
    /// - Parameters:
    ///   - draft: The editor's current text.
    ///   - memoryID: The memory being left, or nil when none was open.
    mutating func park(_ draft: String, for memoryID: String?) {
        guard let memoryID else {
            return
        }
        if isDirty(draft) {
            parked[memoryID] = draft
        } else {
            parked.removeValue(forKey: memoryID)
        }
    }

    /// Seeds the editor for a memory, restoring its parked draft when it has one.
    ///
    /// - Parameters:
    ///   - memoryID: The memory being opened, or nil when the detail is being closed.
    ///   - stored: That memory's stored content, empty when there is none.
    /// - Returns: The text the editor should show.
    mutating func open(_ memoryID: String?, stored: String) -> String {
        seeded = stored
        return memoryID.flatMap { parked[$0] } ?? stored
    }

    /// Re-seeds after the store answered with text the editor should now show.
    mutating func reseed(_ stored: String) {
        seeded = stored
    }

    /// Drops a parked draft, because it was saved or its memory is gone.
    mutating func drop(_ memoryID: String) {
        parked.removeValue(forKey: memoryID)
    }

    /// Keeps only the parked drafts whose memory still exists.
    ///
    /// Called with the ids of an *unfiltered* listing only: a narrowed listing proves
    /// nothing about the memories it merely hides, and pruning against one would throw
    /// away their drafts.
    mutating func prune(keeping ids: Set<String>) {
        parked = parked.filter { id, _ in ids.contains(id) }
    }

    /// Trims surrounding whitespace and newlines, the way the store does on write.
    private static func trimmed(_ text: String) -> String {
        text.trimmingCharacters(in: .whitespacesAndNewlines)
    }
}
