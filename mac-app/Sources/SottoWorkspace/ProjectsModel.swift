// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Combine
import Foundation
import OrchestratorClient

/// The view model behind the Projects pane: the project list, the open project's chats,
/// its instructions draft, and its per-project tool overrides.
///
/// It owns exactly the state the pane renders and talks to the orchestrator only through
/// `ProjectsService`, so the whole surface is driven by a scripted double in the unit gate.
///
/// **Overrides are sent whole.** `PATCH /v1/projects/{id}` replaces `tool_overrides`
/// rather than merging it (`docs/specs/data-and-rest.md` section 4.11), which is what
/// makes "return this tool to inherit" expressible at all: a merge has no way to say
/// "remove this key". So every toggle rebuilds the map from the open project and sends
/// the result.
///
/// **The instructions draft is not auto-saved.** Project instructions are prepended to
/// every turn in the project (`docs/specs/agent-loop.md`), so a half-typed sentence
/// written through on each keystroke would be steering the model while it is being
/// typed. The draft is local until the human saves it.
@MainActor
public final class ProjectsModel: ObservableObject {
    /// The project list, most recent first.
    @Published public private(set) var projects: [Project] = []
    /// The open project, or nil when none is open.
    @Published public private(set) var selection: String?
    /// The open project's chats, most recent first.
    @Published public private(set) var chats: [Chat] = []
    /// The tool catalog the override editor renders rows from.
    @Published public private(set) var tools: [ToolCatalogEntry] = []
    /// The account-wide verdict per tool, by name: what an unset project override
    /// inherits. Empty when the policy read has not succeeded.
    @Published public private(set) var globalEffective: [String: Bool] = [:]
    /// What the surface is doing.
    @Published public private(set) var phase: ProjectsPhase = .idle
    /// The last failure, in words safe to show, or nil.
    @Published public private(set) var errorMessage: String?
    /// Set (and kept on screen) when the brain has no policy route, so the override
    /// editor can explain its plain "Default" segments. Cleared by a policy read that works.
    @Published public private(set) var toolsNotice: String?
    /// The instructions editor's text for the open project.
    @Published public var instructionsDraft = ""

    private let service: ProjectsService
    private var chatsToken = 0
    /// Unsaved instruction drafts, by project id, for projects that are not open.
    ///
    /// Switching projects would otherwise throw away whatever the human had typed and
    /// not yet saved, and a click on the wrong row in the list is an easy mistake. An
    /// entry lives only while it differs from what is stored; saving or reverting it
    /// removes it, so this never resurrects text the human already committed.
    private var stashedDrafts: [String: String] = [:]

    /// Creates the model over its data-plane seam.
    public init(service: ProjectsService) {
        self.service = service
    }

    /// The open project, or nil.
    public var selectedProject: Project? {
        projects.first { $0.id == selection }
    }

    /// Whether the instructions draft differs from what is stored.
    ///
    /// Compared trimmed, on both sides, because that is what a save would send: a
    /// trailing newline is not a change worth offering to write.
    public var hasUnsavedInstructions: Bool {
        guard let project = selectedProject else {
            return false
        }
        return trimmed(instructionsDraft) != trimmed(project.instructions ?? "")
    }

    /// What the open project says about one tool.
    ///
    /// A phone tool stored as on reads as Default: the loop ignores a project-scope
    /// "on" for it (tools.md 4.2), so showing "On" would promise what does not happen.
    public func overrideState(for tool: String) -> ToolOverrideState {
        let stored = selectedProject?.toolOverrides[tool]
        if stored == true, isPhoneTool(tool) {
            return .inherit
        }
        return ToolOverrideState.from(stored)
    }

    /// The segments the editor offers for one tool: a phone tool can only be left at
    /// Default or turned off for a project.
    public func options(for tool: ToolCatalogEntry) -> [ToolOverrideState] {
        ToolOverrideState.options(forExecutor: tool.executor)
    }

    /// The label for one segment of one tool's picker. Default carries the account-wide
    /// verdict it resolves to, when the server has said what that is.
    public func label(for state: ToolOverrideState, tool: String) -> String {
        state.label(defaultEffective: globalEffective[tool])
    }

    private func isPhoneTool(_ name: String) -> Bool {
        tools.first { $0.name == name }?.executor == "phone"
    }

    // MARK: - Loading

    /// Loads the project list and the tool catalog, opening the newest project.
    ///
    /// Safe to call again (the pane's `task` runs it on appear): it keeps the open
    /// project rather than jumping back to the newest, and only closes it when the
    /// server no longer has it (deleted from another surface).
    public func load() async {
        let owned = phase == .idle
        if owned {
            phase = .loading
        }
        // Read before the refresh, not after: once the list carries a remote edit, a draft
        // holding the previous stored text also "differs from stored", and the two cases
        // (the human typed, someone else edited) become indistinguishable.
        let hadTypedDraft = hasUnsavedInstructions
        let listed = await refreshProjects()
        await refreshTools()
        if owned, phase == .loading {
            phase = .idle
        }
        guard listed else {
            return
        }
        if let selection, !projects.contains(where: { $0.id == selection }) {
            await open(nil, clearingError: false)
        } else if selection == nil, let newest = projects.first {
            await open(newest.id, clearingError: false)
        } else if !hadTypedDraft {
            // The open project may have been edited elsewhere (the phone, a script) since
            // the last read. A clean draft is re-seeded so the editor shows what is
            // actually stored; leaving the old text there would light up Save on its own
            // and writing it would silently revert the other edit. A dirty draft is left
            // alone, because the human's unsaved text outranks a background refresh.
            instructionsDraft = selectedProject?.instructions ?? ""
        }
        stashedDrafts = stashedDrafts.filter { id, _ in projects.contains { $0.id == id } }
    }

    /// Opens a project and loads its chats, or closes the open one with nil.
    ///
    /// Dismisses any error banner, because the human just asked for something else and
    /// a failure from the last thing is no longer what they are looking at.
    public func select(_ projectID: String?) async {
        await open(projectID, clearingError: true)
    }

    /// Opens a project, optionally leaving a reported failure on screen.
    ///
    /// `load` opens through here with the clearing off: its own automatic open would
    /// otherwise wipe the banner describing why the load partly failed, and the human
    /// would see a silently incomplete pane.
    private func open(_ projectID: String?, clearingError: Bool) async {
        stashOutgoingDraft()
        selection = projectID
        chats = []
        if clearingError {
            errorMessage = nil
        }
        let stored = projects.first { $0.id == projectID }?.instructions ?? ""
        instructionsDraft = projectID.flatMap { stashedDrafts[$0] } ?? stored
        chatsToken += 1
        let token = chatsToken
        guard let projectID else {
            return
        }
        do {
            let listed = try await service.chats(projectID: projectID)
            // A second click while this one was in flight owns the surface now, and its
            // list must not be overwritten by this late answer.
            guard token == chatsToken else {
                return
            }
            chats = listed
        } catch {
            guard token == chatsToken else {
                return
            }
            report(error)
        }
    }

    // MARK: - Create, rename, delete

    /// Creates a project and opens it.
    ///
    /// A blank name is refused here rather than sent: the contract rejects it with a 422
    /// (section 4.1), and turning a mis-click into an error banner helps nobody.
    public func create(name: String) async {
        let resolved = trimmed(name)
        guard !resolved.isEmpty else {
            return
        }
        errorMessage = nil
        phase = .saving
        defer { phase = .idle }
        do {
            let created = try await service.createProject(name: resolved)
            projects.insert(created, at: 0)
            await select(created.id)
        } catch {
            report(error)
        }
    }

    /// Renames a project.
    ///
    /// A project always has a name, so a blank one is refused rather than sent as a
    /// clear (section 4.11 makes an explicit null name a 422).
    public func rename(id: String, to name: String) async {
        let resolved = trimmed(name)
        guard !resolved.isEmpty else {
            return
        }
        await apply(ProjectEdit(name: resolved), to: id)
    }

    /// Saves the instructions draft onto the open project.
    ///
    /// A draft that trims to empty clears the instructions with an explicit null rather
    /// than storing a blank string, so "no instructions" is one state and not two.
    public func saveInstructions() async {
        guard let project = selectedProject, hasUnsavedInstructions else {
            return
        }
        let resolved = trimmed(instructionsDraft)
        let edit = ProjectEdit(instructions: resolved.isEmpty ? .cleared : .set(resolved))
        let saved = await apply(edit, to: project.id)
        // Re-seed only on success, and only while the same project is still open: a
        // failed write must leave what the human typed exactly where it is, or the
        // error banner would arrive with their text already silently reverted.
        guard saved else {
            return
        }
        stashedDrafts.removeValue(forKey: project.id)
        guard selection == project.id else {
            return
        }
        // Show the trimmed text that is actually in effect rather than the whitespace
        // they happened to type around it.
        instructionsDraft = selectedProject?.instructions ?? ""
    }

    /// Sets, changes, or removes the open project's override for one tool.
    ///
    /// The whole map goes over the wire, rebuilt from the open project: the endpoint
    /// replaces rather than merges, which is the only way `inherit` (drop the key) can
    /// be expressed.
    public func setOverride(tool: String, to state: ToolOverrideState) async {
        guard let project = selectedProject else {
            return
        }
        // A phone tool stored as on is dropped from the map: the loop ignores it, the
        // picker shows it as Default so the user cannot clear it, and the server refuses
        // a map that still carries it (`invalid_tool_policy`). Re-sending it would make
        // every edit to such a project fail.
        //
        // A name the catalog does not list (a tool since removed, or a stale key from an
        // older install) is dropped for the same reason: the server answers it
        // `unknown_tool`, so resending it would lock the project out of every edit.
        //
        // Without the catalog there is nothing to check names against, and the endpoint
        // replaces the whole map, so a partial one would silently erase overrides.
        guard !tools.isEmpty else {
            errorMessage = "The tool list could not be read, so overrides cannot be edited yet."
            return
        }
        let catalogNames = Set(tools.map(\.name))
        var overrides = project.toolOverrides.filter { name, enabled in
            catalogNames.contains(name) && !(enabled && isPhoneTool(name))
        }
        if let value = state.storedValue {
            overrides[tool] = value
        } else {
            overrides.removeValue(forKey: tool)
        }
        await apply(ProjectEdit(toolOverrides: overrides), to: project.id)
    }

    /// Deletes a project, closing it first when it is the open one.
    ///
    /// The delete cascades server-side to the project's chats, their messages, its tool
    /// policies, and its memories (section 4.12), which is why the pane confirms first
    /// and why nothing here tries to preserve the per-project chat list.
    public func delete(id: String) async {
        errorMessage = nil
        phase = .saving
        do {
            try await service.deleteProject(id: id)
        } catch {
            report(error)
            phase = .idle
            return
        }
        phase = .idle
        projects.removeAll { $0.id == id }
        if selection == id {
            await open(nil, clearingError: false)
        }
    }

    // MARK: - Plumbing

    /// Sends one edit and writes the answer back into the list.
    ///
    /// - Returns: Whether the edit reached the server and was applied locally.
    @discardableResult private func apply(_ edit: ProjectEdit, to projectID: String) async -> Bool {
        guard !edit.isEmpty else {
            return false
        }
        errorMessage = nil
        phase = .saving
        defer { phase = .idle }
        do {
            let updated = try await service.updateProject(id: projectID, edit: edit)
            guard let index = projects.firstIndex(where: { $0.id == projectID }) else {
                return false
            }
            projects[index] = updated
            return true
        } catch {
            report(error)
            return false
        }
    }

    /// Re-reads the project list.
    ///
    /// - Returns: Whether the listing succeeded.
    @discardableResult private func refreshProjects() async -> Bool {
        do {
            projects = try await service.projects()
            return true
        } catch {
            report(error)
            return false
        }
    }

    /// Re-reads the tool catalog and the account-wide policy.
    ///
    /// A catalog failure is reported but not fatal: the project list, its chats, and its
    /// instructions are all still usable, and only the override editor has nothing to
    /// draw. Treating it as fatal would make a tools-endpoint hiccup blank the pane. The
    /// policy read is reported too, but its fallback is only a plainer label: without it a
    /// Default segment just says "Default".
    private func refreshTools() async {
        do {
            tools = try await service.tools()
        } catch {
            report(error)
        }
        do {
            let entries = try await service.globalToolPolicy()
            globalEffective = Dictionary(
                entries.map { ($0.name, $0.effective) },
                uniquingKeysWith: { _, latest in latest }
            )
            toolsNotice = nil
        } catch {
            globalEffective = [:]
            if isOlderBrain(error) {
                toolsNotice = olderBrainMessage
            } else {
                toolsNotice = nil
                errorMessage = describePolicyReadError(error)
            }
        }
    }

    /// Parks the open project's draft when it is unsaved, so leaving does not lose it.
    ///
    /// The entry is removed rather than kept when the draft matches what is stored, so a
    /// saved (or manually reverted) draft is never resurrected on the way back.
    private func stashOutgoingDraft() {
        guard let current = selection else {
            return
        }
        if hasUnsavedInstructions {
            stashedDrafts[current] = instructionsDraft
        } else {
            stashedDrafts.removeValue(forKey: current)
        }
    }

    /// Trims surrounding whitespace and newlines, the way the contract does on write.
    private func trimmed(_ text: String) -> String {
        text.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// Records a failure in words the pane can show.
    private func report(_ error: Error) {
        errorMessage = describeWorkspaceError(error)
    }
}
