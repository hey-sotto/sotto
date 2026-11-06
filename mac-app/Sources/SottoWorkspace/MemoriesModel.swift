// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Combine
import Foundation
import OrchestratorClient

/// The view model behind the Memory pane: what the brain has remembered across chats,
/// which scope each fact sits behind, and the edits that change or forget it.
///
/// It owns exactly the state the pane renders and talks to the orchestrator only through
/// `MemoriesService`, so the whole surface is driven by a scripted double in the unit gate.
///
/// **Scope moves are one edit, never two.** `scope` and `project_id` are coupled in the
/// contract (`docs/specs/memory.md` section 1.1), so the model only ever expresses a move
/// as a `MemoryScopeAssignment`. There is deliberately no "change the project" operation
/// separate from "change the scope": the store reads a lone `project_id` of null as
/// "unchanged", so a two-step move could strand a memory in an invalid pairing.
///
/// **The content draft is not auto-saved.** A memory is injected verbatim into later,
/// unrelated turns, so a half-typed sentence written through on each keystroke would be
/// steering the model while it is being typed. The draft is local until the human saves.
@MainActor
public final class MemoriesModel: ObservableObject {
    /// The memories matching the active filter, most recently edited first.
    @Published public private(set) var memories: [Memory] = []
    /// Every project, for the scope picker and for naming a scoped memory.
    @Published public private(set) var projects: [Project] = []
    /// Which memories the list covers.
    @Published public private(set) var filter: MemoryFilter = .all
    /// The open memory, or nil when none is open.
    @Published public private(set) var selection: String?
    /// What the surface is doing.
    @Published public private(set) var phase: MemoriesPhase = .idle
    /// The last failure, in words safe to show, or nil.
    @Published public private(set) var errorMessage: String?
    /// The content editor's text for the open memory.
    @Published public var contentDraft = ""

    private let service: MemoriesService
    /// Guards against a slow listing landing after a newer one (a filter switch).
    private var listingToken = 0
    /// The editor's draft bookkeeping: what was last seeded, and what is parked.
    private var drafts = MemoryDraftBook()

    /// Creates the model over its data-plane seam.
    public init(service: MemoriesService) {
        self.service = service
    }

    /// The open memory, or nil.
    public var selectedMemory: Memory? {
        memories.first { $0.id == selection }
    }

    /// Whether the human has typed something into the draft that is not stored yet.
    public var hasUnsavedContent: Bool {
        selection != nil && drafts.isDirty(contentDraft)
    }

    /// The projects a scope picker offers: every project but the implicit default one
    /// and its leftover copies, which neither app shows as a project
    /// (`Project.isShownAsProject`, `docs/specs/data-and-rest.md` section 3.1).
    public var scopeProjects: [Project] {
        projects.filter(\.isShownAsProject)
    }

    /// The open memory's project id when that project is the default or a leftover copy
    /// of it, so the picker shows it as "No project" without offering it; else nil.
    public var selectedNoProjectScope: String? {
        guard case let .project(id)? = selectedScope,
              projects.contains(where: { $0.id == id && !$0.isShownAsProject })
        else {
            return nil
        }
        return id
    }

    /// The name of a project ("No project" for the default one and its leftover copies),
    /// or nil when this build cannot resolve it.
    ///
    /// Nil is a real answer, not a gap to paper over: the project cascade is not atomic
    /// across the two stores (`docs/specs/data-and-rest.md` section 4.12), so a memory
    /// can outlive the project that scoped it. This pane is where such a row is
    /// forgotten, so it has to be renderable rather than hidden.
    public func projectName(for projectID: String) -> String? {
        guard let project = projects.first(where: { $0.id == projectID }) else {
            return nil
        }
        // The default project is "no project" to the owner, as the scope picker says.
        return project.isShownAsProject ? project.name : "No project"
    }

    /// The scope assignment the open memory currently sits at, or nil when none is open.
    public var selectedScope: MemoryScopeAssignment? {
        guard let memory = selectedMemory else {
            return nil
        }
        guard memory.scope == .project, let projectID = memory.projectID else {
            return .global
        }
        return .project(projectID)
    }

    // MARK: - Loading

    /// Loads the memory listing and the project names.
    ///
    /// Safe to call again (the pane's `task` runs it on appear): it keeps the open memory
    /// rather than jumping back to the newest, and only closes it when the server no
    /// longer has it (forgotten from another surface, or expired by retention).
    public func load() async {
        let owned = phase == .idle
        if owned {
            phase = .loading
        }
        let listed = await refreshMemories()
        await refreshProjects()
        if owned, phase == .loading {
            phase = .idle
        }
        guard listed else {
            return
        }
        reconcileSelection()
        // Pruned only against the unfiltered listing, which is the only one that proves a
        // memory is gone. Pruning against a narrowed listing would throw away the drafts
        // of every memory the current filter merely hides.
        if filter == .all {
            drafts.prune(keeping: Set(memories.map(\.id)))
        }
    }

    /// Switches which memories the list covers and re-reads it.
    ///
    /// The narrowing happens at the endpoint rather than in the pane: the scope filter is
    /// the contract's own pre-filter (memory.md section 2), and reproducing it locally
    /// would be a second, drifting implementation of the one rule that must not drift.
    public func setFilter(_ filter: MemoryFilter) async {
        self.filter = filter
        errorMessage = nil
        phase = .loading
        defer {
            if phase == .loading {
                phase = .idle
            }
        }
        guard await refreshMemories() else {
            return
        }
        reconcileSelection()
    }

    /// Opens a memory, or closes the open one with nil.
    public func select(_ memoryID: String?) async {
        errorMessage = nil
        open(memoryID)
    }

    // MARK: - Add, edit, forget

    /// Stores a new memory and opens it.
    ///
    /// Blank content is refused here rather than sent: the store rejects it with a 422
    /// (`content_empty`), and turning a mis-click into an error banner helps nobody.
    public func add(content: String, scope: MemoryScopeAssignment) async {
        let resolved = trimmed(content)
        guard !resolved.isEmpty else {
            return
        }
        errorMessage = nil
        phase = .saving
        defer { phase = .idle }
        do {
            let created = try await service.createMemory(content: resolved, scope: scope)
            guard matchesFilter(created) else {
                // The add sheet offers every scope, so a memory can land outside the list
                // the human is looking at. Following it there beats closing the sheet on a
                // successful write with nothing on screen to show for it, which reads as a
                // failure and invites typing the same memory a second time.
                await setFilter(MemoriesModel.filter(matching: created))
                open(created.id)
                return
            }
            memories.insert(created, at: 0)
            open(created.id)
        } catch {
            report(error)
        }
    }

    /// Saves the content draft onto the open memory, re-embedding it server-side.
    ///
    /// A draft that trims to empty is refused rather than sent as a clear: unlike project
    /// instructions there is no "no content" state for a memory, and a memory with
    /// nothing in it would be a row that can never be recalled.
    public func saveContent() async {
        guard let memory = selectedMemory, hasUnsavedContent else {
            return
        }
        let resolved = trimmed(contentDraft)
        guard !resolved.isEmpty else {
            errorMessage = "A memory needs some text. Forget it instead of emptying it."
            return
        }
        let inFlightDraft = contentDraft
        let saved = await apply(MemoryEdit(content: resolved), to: memory.id)
        // Re-seed only on success, and only while the same memory is still open: a failed
        // write must leave what the human typed exactly where it is, or the error banner
        // would arrive with their text already silently reverted.
        guard saved else {
            return
        }
        drafts.drop(memory.id)
        guard selection == memory.id, let stored = selectedMemory?.content else {
            return
        }
        drafts.reseed(stored)
        // The editor stays live during the round trip (only Save is disabled), and a
        // server-side re-embed makes that round trip long enough to type into. Anything
        // typed since the write went out is newer than what came back, so it stays.
        guard contentDraft == inFlightDraft else {
            return
        }
        contentDraft = stored
    }

    /// Moves the open memory to another scope, carrying the coupled project with it.
    public func move(to scope: MemoryScopeAssignment) async {
        guard let memory = selectedMemory, scope != selectedScope else {
            return
        }
        await apply(MemoryEdit(scope: scope), to: memory.id)
    }

    /// Pins or unpins the open memory, exempting it from retention (memory.md 3).
    public func setPinned(_ pinned: Bool) async {
        guard let memory = selectedMemory, memory.pinned != pinned else {
            return
        }
        await apply(MemoryEdit(pinned: pinned), to: memory.id)
    }

    /// Forgets a memory: a hard delete of the row and its vector, with nothing to undo it.
    public func forget(id: String) async {
        errorMessage = nil
        phase = .saving
        do {
            try await service.deleteMemory(id: id)
        } catch {
            report(error)
            phase = .idle
            return
        }
        phase = .idle
        memories.removeAll { $0.id == id }
        drafts.drop(id)
        if selection == id {
            open(nil)
        }
    }

    // MARK: - Plumbing

    /// Sends one edit and writes the answer back into the list.
    ///
    /// A memory that the edit moved out of the active filter leaves the list rather than
    /// sitting there under a heading it no longer belongs to.
    ///
    /// - Returns: Whether the edit reached the server and was applied locally.
    @discardableResult private func apply(_ edit: MemoryEdit, to memoryID: String) async -> Bool {
        guard !edit.isEmpty else {
            return false
        }
        errorMessage = nil
        phase = .saving
        defer { phase = .idle }
        do {
            let updated = try await service.updateMemory(id: memoryID, edit: edit)
            guard let index = memories.firstIndex(where: { $0.id == memoryID }) else {
                return false
            }
            if matchesFilter(updated) {
                memories[index] = updated
            } else {
                memories.remove(at: index)
                drafts.drop(memoryID)
                if selection == memoryID {
                    open(nil)
                }
            }
            return true
        } catch {
            report(error)
            return false
        }
    }

    /// Re-reads the listing for the active filter, dropping a late answer.
    ///
    /// - Returns: Whether this call's listing is the one that landed.
    @discardableResult private func refreshMemories() async -> Bool {
        listingToken += 1
        let token = listingToken
        do {
            let listed = try await service.memories(filter: filter)
            // A newer listing (a filter switch, a reload) owns the surface now, and its
            // rows must not be overwritten by this late answer.
            guard token == listingToken else {
                return false
            }
            memories = listed.sorted { $0.updatedAt > $1.updatedAt }
            return true
        } catch {
            guard token == listingToken else {
                return false
            }
            report(error)
            return false
        }
    }

    /// Re-reads the project names.
    ///
    /// A failure is reported but not fatal: the memories, their text, and the forget
    /// action are all still usable, and only the project labels and the scope picker have
    /// nothing to draw. Treating it as fatal would let a projects-endpoint hiccup blank a
    /// pane that is about something else.
    private func refreshProjects() async {
        do {
            projects = try await service.projects()
        } catch {
            report(error)
        }
    }

    /// Points the surface at something sensible after the listing changed under it.
    ///
    /// A selection the new listing no longer carries falls back to its newest row rather
    /// than to nothing. Nothing was done to that memory here (the list changed because
    /// the filter moved, or because another surface wrote): leaving the detail blank
    /// would read as "there is nothing to see" while rows sit right next to it. A
    /// deliberate forget is the opposite case and does close the detail.
    private func reconcileSelection() {
        guard let selection, memories.contains(where: { $0.id == selection }) else {
            open(memories.first?.id)
            return
        }
        guard !hasUnsavedContent else {
            return
        }
        // The open memory may have been edited elsewhere (the phone, a capture
        // confirmation) since the last read. A clean draft is re-seeded so the editor
        // shows what is actually stored; a dirty one is left alone, because the human's
        // unsaved text outranks a background refresh.
        guard let stored = selectedMemory?.content else {
            return
        }
        contentDraft = stored
        drafts.reseed(stored)
    }

    /// Points the surface at a memory (or at nothing), parking any unsaved draft first.
    private func open(_ memoryID: String?) {
        drafts.park(contentDraft, for: selection)
        selection = memoryID
        let stored = memories.first { $0.id == memoryID }?.content ?? ""
        contentDraft = drafts.open(memoryID, stored: stored)
    }

    /// The narrowest filter that lists one memory, for following it after a write.
    private static func filter(matching memory: Memory) -> MemoryFilter {
        guard memory.scope == .project, let projectID = memory.projectID else {
            return .global
        }
        return .project(projectID)
    }

    /// Whether a memory belongs in the list the active filter describes.
    private func matchesFilter(_ memory: Memory) -> Bool {
        switch filter {
        case .all:
            true
        case .global:
            memory.scope == .global
        case let .project(id):
            memory.scope == .project && memory.projectID == id
        }
    }

    /// Trims surrounding whitespace and newlines, the way the store does on write.
    private func trimmed(_ text: String) -> String {
        text.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// Records a failure in words the pane can show.
    private func report(_ error: Error) {
        errorMessage = describeWorkspaceError(error)
    }
}
