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

    /// Replaces a note's text, then re-reads the notes so the meter follows.
    ///
    /// The text is trimmed the way the server stores it, and a blank one is refused
    /// rather than sent (the route answers it with a 422). To remove a note, delete it.
    func editNote(id: String, content: String) async {
        let resolved = content.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !resolved.isEmpty, let projectID = selection else {
            return
        }
        let saved = await runSaving { _ = try await service.editNote(id: id, content: resolved) }
        guard saved else {
            return
        }
        await refreshNotes(projectID: projectID)
    }

    /// Deletes a note, then re-reads the notes so the meter follows.
    func deleteNote(id: String) async {
        guard let projectID = selection, await runSaving({ try await service.deleteNote(id: id) }) else {
            return
        }
        await refreshNotes(projectID: projectID)
    }

    /// Reads one project's notes into the pane, if that project is still open.
    ///
    /// A brain that predates notes answers the route with a 404, which shows as a quiet
    /// notice in the notes section rather than as an error on every project opened.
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
            if isOlderBrain(error) {
                notesNotice = "The brain is older than this app and keeps no project notes."
            } else {
                report(error)
            }
        }
    }

    /// Runs one write with the pane in its saving phase, reporting a failure.
    ///
    /// - Returns: Whether the write succeeded.
    internal func runSaving(_ write: () async throws -> Void) async -> Bool {
        errorMessage = nil
        phase = .saving
        defer { phase = .idle }
        do {
            try await write()
            return true
        } catch {
            report(error)
            return false
        }
    }
}
