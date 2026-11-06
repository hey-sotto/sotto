// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import OrchestratorClient

/// The open project's notes: the grouped list, the meter, and the owner's edits and
/// deletes (`docs/specs/data-and-rest.md` sections 4.13 to 4.15).
public extension ProjectsModel {
    /// The meter line, "Notes use N of 600 tokens", or nil before the notes are read.
    var notesMeterText: String? {
        notesView.map { "Notes use \($0.tokensUsed) of \($0.tokenCap) tokens" }
    }

    /// The most characters a note may hold (data-and-rest.md section 4.14).
    nonisolated static let noteContentLimit = 500

    /// A note as the server stores it: every whitespace run (newlines included) is one
    /// space, and the ends are trimmed.
    nonisolated static func normalizedNote(_ content: String) -> String {
        content
            .split(whereSeparator: \.isWhitespace)
            .joined(separator: " ")
    }

    /// The length the server checks against the limit: its characters are code points.
    nonisolated static func noteLength(_ content: String) -> Int {
        normalizedNote(content).unicodeScalars.count
    }

    /// Replaces a note's text, then re-reads the notes so the meter follows.
    ///
    /// The text is normalized the way the server stores it. A blank note is refused (to
    /// remove a note, delete it), and so is one over the limit, which the route would
    /// answer with a 422; both are said in words rather than sent.
    ///
    /// - Returns: Whether the edit was stored, so the editor stays open until it is.
    @discardableResult
    func editNote(id: String, content: String) async -> Bool {
        // The editor shows this model's error when an edit fails, so one left over from
        // an earlier action must not stand in for this one's.
        errorMessage = nil
        let resolved = Self.normalizedNote(content)
        guard let projectID = selection else {
            return false
        }
        guard !resolved.isEmpty else {
            errorMessage = "A note cannot be empty. To remove it, delete it."
            return false
        }
        guard resolved.unicodeScalars.count <= Self.noteContentLimit else {
            errorMessage = "A note can be at most \(Self.noteContentLimit) characters."
            return false
        }
        if let failure = await runSaving({ _ = try await service.editNote(id: id, content: resolved) }) {
            await refreshNotesIfGone(after: failure, projectID: projectID)
            return false
        }
        await refreshNotes(projectID: projectID)
        return true
    }

    /// Deletes a note, then re-reads the notes so the meter follows.
    func deleteNote(id: String) async {
        guard let projectID = selection else {
            return
        }
        if let failure = await runSaving({ try await service.deleteNote(id: id) }) {
            await refreshNotesIfGone(after: failure, projectID: projectID)
            return
        }
        await refreshNotes(projectID: projectID)
    }

    /// Re-reads the notes after a write that found its note gone, keeping the error.
    ///
    /// Extraction can drop or rewrite a note it wrote after any turn of a shared chat,
    /// and the phone can delete one, so the note on screen may no longer exist. Its 404
    /// then says so, and the list must follow, or every retry fails the same way. Any other
    /// failure leaves the list alone: a read that cannot reach the brain would only
    /// blank it.
    private func refreshNotesIfGone(after failure: Error, projectID: String) async {
        guard case OrchestratorError.api(404, _, _, _, _) = failure else {
            return
        }
        await refreshNotes(projectID: projectID)
    }

    /// Reads one project's notes into the pane, if that project is still open.
    ///
    /// A 404 for an unknown project means the project was deleted elsewhere, so the list
    /// is reloaded. A brain that predates notes answers the route with a bare 404, which
    /// shows as a quiet notice in the notes section rather than as an error on every
    /// project opened.
    internal func refreshNotes(projectID: String) async {
        notesToken += 1
        let token = notesToken
        do {
            let view = try await service.notes(projectID: projectID)
            guard token == notesToken, selection == projectID else {
                return
            }
            notesView = view
            noteGroups = groupNotes(view.notes)
            notesNotice = nil
        } catch {
            guard token == notesToken, selection == projectID else {
                return
            }
            notesView = nil
            noteGroups = []
            if Self.isUnknownProject(error) {
                // Deleted elsewhere since the list was read: reload, which closes it.
                await load()
            } else if isOlderBrain(error) {
                notesNotice = "The brain is older than this app and keeps no project notes."
            } else {
                report(error)
            }
        }
    }

    /// Whether a failure is the contract's 404 for an unknown project
    /// (data-and-rest.md sections 4.10 and 4.13), as opposed to a route this brain lacks.
    ///
    /// The contract's 404 carries the `not_found` code (and `param` `project_id`); a
    /// route the brain does not have answers a 404 with no code at all.
    nonisolated static func isUnknownProject(_ error: Error) -> Bool {
        guard case let OrchestratorError.api(404, message, _, param, code) = error else {
            return false
        }
        return code == "not_found" || param == "project_id" || message.hasPrefix("unknown project")
    }

    /// Runs one write with the pane in its saving phase, reporting a failure.
    ///
    /// - Returns: The failure, or nil when the write succeeded.
    internal func runSaving(_ write: () async throws -> Void) async -> Error? {
        errorMessage = nil
        phase = .saving
        defer { phase = .idle }
        do {
            try await write()
            return nil
        } catch {
            report(error)
            return error
        }
    }
}
