// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Combine
import Foundation
import OrchestratorClient
import Supervisor

/// What the Settings surface is doing right now.
public enum SettingsPhase: Sendable, Equatable {
    /// Nothing in flight.
    case idle
    /// A save is running.
    case saving
    /// The last save succeeded and nothing has been edited since.
    case saved
}

/// The view model behind Settings: a draft the controls edit, the saved values it is
/// compared against, and the effects a save has on the running appliance.
///
/// **Nothing is optimistic.** A save validates first and writes only then, so a port
/// the app cannot bind never reaches a launch spec, and a tool toggle is shown as on
/// only after the canonical store accepted it and a re-read says so. The alternative
/// (write locally, roll back on the error) shows a capability the phone does not
/// actually have.
///
/// The draft is public and mutable because the controls bind straight to it; everything
/// that has to stay consistent (the two linked launch toggles, tool enablement) goes
/// through a method instead.
@MainActor
public final class SettingsModel: ObservableObject {
    /// The values the controls edit.
    @Published public var draft: SottoSettings
    /// What was last persisted, which is what "dirty" is measured against.
    @Published public private(set) var saved: SottoSettings
    /// The tool registry, in declaration order. Empty without an orchestrator seam.
    @Published public private(set) var tools: [ToolCatalogEntry] = []
    /// Set instead of an error when the brain has no policy route, so the Tools group can
    /// replace its toggles with a plain instruction to update the brain.
    @Published public private(set) var toolsNotice: String?
    /// What the surface is doing.
    @Published public private(set) var phase: SettingsPhase = .idle
    /// The last failure, in words safe to show, or nil.
    @Published public private(set) var errorMessage: String?
    /// A one-line "found it" note under the web search row after a detected URL was saved,
    /// or nil. It lasts until the user saves a different URL.
    @Published public private(set) var searxngNotice: String?

    /// The "found it" note, only while the field still holds the URL it describes.
    public var visibleSearxngNotice: String? {
        draft.searxngURL == detectedURL ? searxngNotice : nil
    }

    private let store: SettingsStore
    private let applier: SettingsApplier
    private let toolPolicy: ToolPolicyService?
    private let searxng: SearxngProbing?
    private var detection: Task<String?, Never>?
    /// The URL `detectSearxng` last saved, which the notice describes.
    private var detectedURL: String?
    /// The orchestrator's global policy read, by tool name. Empty until the first read.
    @Published private var policy: [String: ToolPolicyEntry] = [:]

    /// Creates the model over its seams.
    ///
    /// - Parameters:
    ///   - store: Where the values persist.
    ///   - applier: What a save does to the fleet and the login item.
    ///   - tools: The orchestrator seam behind the Tools group, or nil to leave the
    ///     group out (a preview, or a Mac whose brain has never been reached).
    ///   - searxng: Finds a SearXNG already running on this Mac, or nil to never look.
    public init(
        store: SettingsStore,
        applier: SettingsApplier,
        tools: ToolPolicyService? = nil,
        searxng: SearxngProbing? = nil
    ) {
        self.store = store
        self.applier = applier
        toolPolicy = tools
        self.searxng = searxng
        let loaded = store.load()
        draft = loaded
        saved = loaded
    }

    /// Whether the draft differs from what is persisted.
    public var isDirty: Bool {
        draft.sanitized() != saved
    }

    /// Everything wrong with the draft, in field order.
    public var issues: [SettingsIssue] {
        draft.issues
    }

    /// The issue on one field, or nil when the field is fine.
    ///
    /// - Parameter field: The field to look up.
    public func issue(for field: SettingsField) -> SettingsIssue? {
        draft.issue(for: field)
    }

    /// Why the proxy fields cannot be saved, or nil.
    ///
    /// Only while the switch is on: a URL typed and then switched off is kept and unchecked.
    public var proxyBlockingIssue: String? {
        draft.routeThroughProxy ? draft.issue(for: .ollamaHostOverride)?.message : nil
    }

    // MARK: - Editing

    /// Sets "start at login", keeping the window preference that depends on it honest.
    public func setStartAtLogin(_ enabled: Bool) {
        draft.setStartAtLogin(enabled)
        markEdited()
    }

    /// Sets "open the window at launch", turning on the login item it depends on.
    public func setOpenWindowAtLaunch(_ enabled: Bool) {
        draft.setOpenWindowAtLaunch(enabled)
        markEdited()
    }

    /// Sets whether sotto manages the model engine itself rather than adopting an external one.
    public func setManageModelEngine(_ enabled: Bool) {
        draft.manageModelEngine = enabled
        markEdited()
    }

    /// Sets whether model traffic goes through the proxy. Off keeps the typed URL and key.
    public func setRouteThroughProxy(_ enabled: Bool) {
        draft.routeThroughProxy = enabled
        markEdited()
    }

    /// Sets whether the orchestrator dispatches tools at all.
    public func setToolsEnabled(_ enabled: Bool) {
        draft.toolsEnabled = enabled
        markEdited()
    }

    /// Drops the draft back to what is persisted.
    public func revert() {
        draft = saved
        errorMessage = nil
        phase = .idle
    }

    // MARK: - Saving

    /// Validates, persists, and applies the draft.
    ///
    /// A refused save changes nothing at all: no file written, no service reconfigured.
    public func save() async {
        let clean = draft.sanitized()
        guard clean.isValid else {
            errorMessage = clean.issues.first?.message
            phase = .idle
            return
        }

        let previous = saved
        phase = .saving
        store.save(clean)
        draft = clean
        saved = clean
        errorMessage = nil
        if clean.searxngURL != detectedURL {
            searxngNotice = nil
        }

        await applyEffects(of: clean, replacing: previous)
        phase = .saved
    }

    /// Persists only the two launch toggles, leaving the rest of the draft pending.
    ///
    /// The first-run walkthrough sets these, and it runs over a window whose Settings
    /// pane may have a half-typed port in it; committing the whole draft from there
    /// would save an edit nobody pressed Save on.
    public func saveLaunchPreferences() async {
        var clean = saved
        clean.startAtLogin = draft.startAtLogin
        clean.openWindowAtLaunch = draft.openWindowAtLaunch
        guard clean != saved else {
            return
        }
        let previous = saved
        store.save(clean)
        saved = clean
        await applyEffects(of: clean, replacing: previous)
    }

    /// Persists only the proxy toggle and its two fields, for the first-run model step.
    ///
    /// Like `saveLaunchPreferences`, this leaves the rest of the draft alone, since the
    /// Settings pane behind the sheet may hold an edit nobody pressed Save on.
    ///
    /// A switch that is on with a missing or malformed URL is not saved at all: saving it
    /// would show a proxy that is on while the brain quietly talks to the engine direct.
    public func saveProxyPreferences() async {
        guard proxyBlockingIssue == nil else {
            return
        }
        var clean = saved
        clean.routeThroughProxy = draft.routeThroughProxy
        clean.ollamaHostOverride = draft.ollamaHostOverride
        clean.ollamaApiKey = draft.ollamaApiKey
        clean = clean.sanitized()
        guard clean != saved else {
            return
        }
        let previous = saved
        store.save(clean)
        saved = clean
        await applyEffects(of: clean, replacing: previous)
    }

    /// Fills an empty SearXNG URL from a working instance on this Mac.
    ///
    /// The probe sends a real search that SearXNG forwards upstream, so it runs only while
    /// both the saved and the typed URL are empty. A URL the user set is never replaced. A
    /// hit saves just that field (the rest of the draft stays pending) and reconfigures
    /// the fleet; a running orchestrator still needs a restart to read it.
    ///
    /// - Returns: The saved SearXNG URL when one exists afterwards, else nil.
    @discardableResult
    public func detectSearxng() async -> String? {
        if !saved.searxngURL.isEmpty {
            return saved.searxngURL
        }
        if let detection {
            return await detection.value
        }
        guard let searxng, !draftHoldsURL else {
            return nil
        }
        let task = Task { await runDetection(with: searxng) }
        detection = task
        let url = await task.value
        detection = nil
        return url
    }

    /// Whether the user has typed something into the SearXNG field.
    private var draftHoldsURL: Bool {
        !draft.searxngURL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    private func runDetection(with searxng: SearxngProbing) async -> String? {
        let found = await searxng.detect()
        guard saved.searxngURL.isEmpty else {
            return saved.searxngURL
        }
        guard !draftHoldsURL, let found else {
            return nil
        }
        var url = found.absoluteString
        while url.hasSuffix("/") {
            url.removeLast()
        }
        var clean = saved
        clean.searxngURL = url
        guard clean.isValid else {
            return nil
        }
        let previous = saved
        store.save(clean)
        saved = clean
        draft.searxngURL = url
        detectedURL = url
        searxngNotice = "Found a SearXNG at \(url) and filled it in."
        await applyEffects(of: clean, replacing: previous)
        await loadTools()
        return url
    }

    /// Applies what a save changed outside the settings file.
    ///
    /// A login-item failure is the one partial outcome, and it is reported rather than
    /// rolled back, since it says nothing about the ports the operator just changed.
    private func applyEffects(of clean: SottoSettings, replacing previous: SottoSettings) async {
        if clean.startAtLogin != previous.startAtLogin {
            do {
                try await applier.setLoginItem(enabled: clean.startAtLogin)
            } catch {
                errorMessage = "Could not update the login item: \(error.localizedDescription)"
            }
        }
        // Reconfiguring restarts nothing, but it does rewrite every spec, so it is worth
        // skipping when the operator only changed a launch preference.
        if clean.serviceConfiguration != previous.serviceConfiguration {
            await applier.apply(clean.serviceConfiguration)
        }
    }

    // MARK: - Tools

    /// Whether a tool is enabled globally, as the orchestrator last said.
    ///
    /// The stored global row when there is one, else the effective verdict (which is off
    /// unless something else enables it). The row rather than `effective` when both
    /// exist, so a tool the owner turned on stays shown as on while it is withheld for
    /// lack of a search backend; the toggle is the setting, not the outcome.
    ///
    /// - Parameter name: The tool's registry name.
    public func isToolEnabled(_ name: String) -> Bool {
        guard let entry = policy[name] else {
            return false
        }
        return entry.row?.enabled ?? entry.effective
    }

    /// Reads the tool registry and the global policy.
    ///
    /// Safe to call again (the pane's `task` runs it on appear). Without an orchestrator
    /// seam it is a no-op, which is what leaves the group out of the pane. A failed
    /// policy read leaves every toggle off and says why, rather than showing a stale
    /// state the store may no longer hold.
    public func loadTools() async {
        guard let toolPolicy else {
            return
        }
        do {
            tools = try await toolPolicy.catalog()
        } catch {
            errorMessage = describeWorkspaceError(error)
            return
        }
        await refreshPolicy(from: toolPolicy)
    }

    /// Writes one tool's global default through, then shows what the store now says.
    ///
    /// - Parameters:
    ///   - name: The tool's registry name.
    ///   - enabled: Whether the global scope enables it.
    public func setTool(_ name: String, enabled: Bool) async {
        guard let toolPolicy else {
            return
        }
        do {
            try await toolPolicy.setEnabled(enabled, tool: name)
        } catch {
            errorMessage = describeWorkspaceError(error)
            return
        }
        errorMessage = nil
        await refreshPolicy(from: toolPolicy)
    }

    /// A short reason the Mac cannot run a tool right now, or nil when nothing needs
    /// saying. It follows the catalog's `unavailable_reason`, so it shows whether the
    /// switch is on or off. `web_search` with no backend says it needs a SearXNG URL, or,
    /// once one is saved, that the running orchestrator must restart to pick it up.
    ///
    /// - Parameter name: The tool's registry name.
    public func toolNote(_ name: String) -> String? {
        guard let reason = tools.first(where: { $0.name == name })?.unavailableReason else {
            return nil
        }
        guard reason == "no_search_backend" else {
            return "not available on this Mac right now"
        }
        return saved.searxngURL.isEmpty
            ? "needs a SearXNG URL"
            : "saved, restart the orchestrator in Services to turn it on"
    }

    private func refreshPolicy(from toolPolicy: ToolPolicyService) async {
        do {
            let entries = try await toolPolicy.policy()
            policy = Dictionary(entries.map { ($0.name, $0) }, uniquingKeysWith: { _, latest in latest })
            toolsNotice = nil
        } catch {
            policy = [:]
            if isOlderBrain(error) {
                // Not a fault to retry: say what to do, and the pane shows this in place
                // of toggles that would all read off whatever the store holds.
                toolsNotice = olderBrainMessage
                errorMessage = nil
            } else {
                toolsNotice = nil
                errorMessage = describeWorkspaceError(error)
            }
        }
    }

    /// Clears the "saved" confirmation once the operator edits again.
    private func markEdited() {
        if phase == .saved {
            phase = .idle
        }
    }
}
