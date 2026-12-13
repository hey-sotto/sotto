// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation

// MARK: - SearXNG detection

extension SettingsModel {
    /// Fills an empty SearXNG URL from a working instance on this Mac.
    ///
    /// The probe sends a real search that SearXNG forwards upstream, so it runs only while
    /// both the saved and the typed URL are empty. A URL the user set is never replaced. A
    /// hit saves just that field (the rest of the draft stays pending) and reconfigures
    /// the fleet; a running orchestrator still needs a restart to read it. It does not read
    /// the tool catalog: the Settings pane reads it after this returns.
    ///
    /// - Returns: The saved SearXNG URL when one exists afterwards, else nil.
    @discardableResult
    public func detectSearxng() async -> String? {
        if !saved.searxngURL.isEmpty {
            return saved.searxngURL
        }
        if let detection {
            searxngDetectionWaiters += 1
            defer { searxngDetectionWaiters -= 1 }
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

    /// The "found it" note to announce, once per detection that saved, else nil.
    ///
    /// Editing the field away and back does not bring it again; only a new detection that
    /// saves does.
    public func takeSearxngAnnouncement() -> String? {
        guard announcementPending, let notice = visibleSearxngNotice else {
            return nil
        }
        announcementPending = false
        return notice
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
        announcementPending = true
        await applyEffects(of: clean, replacing: previous)
        return url
    }
}
