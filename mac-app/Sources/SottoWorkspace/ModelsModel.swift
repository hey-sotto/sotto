// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Combine
import Foundation
import OrchestratorClient

/// The view model behind the Models pane: which models the mini has and how each one
/// compares with the recommended model, which single one every turn runs on, which are
/// warm in memory, and the download that adds another.
///
/// It owns exactly the state the pane renders and talks to the orchestrator only
/// through `ModelsService`, so the whole surface (including a complete download) is
/// driven by a scripted double in the unit gate.
///
/// **Nothing here is optimistic.** Picking a model pins it resident server-side before
/// the choice is persisted (`docs/specs/api.md` section 6.1), so a tag the backend
/// rejects never became active there. Writing it into `active` locally and rolling back
/// on the error would show a model the next turn does not use.
///
/// **Residency is read, never inferred.** A successful pin means the model is loaded,
/// but the byte counts and the rest of the resident set only the catalog knows, so a
/// switch is followed by a fresh read rather than by a local edit of `loaded`.
@MainActor
public final class ModelsModel: ObservableObject {
    /// Installed models, sorted by tag.
    @Published public private(set) var installed: [InstalledModel] = []
    /// The model every turn runs on, or nil before the first catalog read lands.
    @Published public private(set) var active: String?
    /// The recommended model's tag, or nil before the first catalog read lands.
    @Published public private(set) var recommended: String?
    /// Where the full model comparison is published, or nil before the first read.
    @Published public private(set) var evaluationsURL: URL?
    /// The models currently resident on the mini.
    @Published public private(set) var loaded: [ResidentModel] = []
    /// The open model, or nil when none is open.
    @Published public private(set) var selection: String?
    /// What the surface is doing.
    @Published public private(set) var phase: ModelsPhase = .idle
    /// The last failure, in words safe to show, or nil.
    @Published public private(set) var errorMessage: String?
    /// The download in progress, or the one that just ended, or nil.
    @Published public private(set) var download: ModelDownload?
    /// The eval run in progress, or the one that just ended, or nil.
    @Published public private(set) var eval: ModelEval?

    private let service: ModelsService
    /// Guards against a slow catalog read landing after a newer one.
    private var catalogToken = 0
    /// The running download, so it can be cancelled and awaited.
    private(set) var downloadTask: Task<Void, Never>?
    /// The running eval, so it can be cancelled and awaited.
    private(set) var evalTask: Task<Void, Never>?
    /// Whether a catalog read has ever landed, which makes a later reload quiet.
    private var hasLoadedCatalog = false
    /// Catalog reads started and not yet answered.
    private var catalogReadsInFlight = 0

    /// Creates the model over its management seam, following `servedModels` if given.
    public init(service: ModelsService, servedModels: ServedModels? = nil) {
        self.service = service
        servedModels?.observe { [weak self] tag in
            self?.applyServed(tag)
        }
    }

    /// The resident entry for a tag, or nil when the model is not loaded.
    public func resident(_ name: String) -> ResidentModel? {
        loaded.first { $0.name == name }
    }

    /// Whether a model is warm in memory, which is what a turn's first token waits on.
    public func isResident(_ name: String) -> Bool {
        resident(name) != nil
    }

    // MARK: - Loading

    /// Reads the catalog.
    ///
    /// Safe to call again (the pane's `task` runs it on appear): it keeps the open
    /// model rather than jumping back, and only moves it when the mini no longer lists
    /// it (removed elsewhere, or never finished downloading).
    public func load() async {
        let owned = phase == .idle
        if owned {
            phase = .loading
        }
        await refreshCatalog()
        if owned, phase == .loading {
            phase = .idle
        }
    }

    /// Re-reads the catalog without entering the loading phase, for a refresh while the
    /// pane is showing (the model in use or a verdict may have changed elsewhere).
    ///
    /// Quiet once a read has landed: it fires every time the app comes forward, and a
    /// banner for a background refresh the human never asked for reads as a fault.
    /// The last catalog stays on screen.
    public func reload() async {
        await refreshCatalog(reportsFailure: !hasLoadedCatalog)
    }

    /// Opens a model, or closes the open one with nil.
    public func select(_ name: String?) {
        errorMessage = nil
        selection = name
    }

    // MARK: - Picking the model in use

    /// Makes one model the single model every turn runs on, pinning it resident.
    ///
    /// - Parameter name: The backend tag to use.
    public func use(_ name: String) async {
        // One switch at a time: a second would race the first to the server.
        guard name != active, phase != .switching else {
            return
        }
        await setActive(name)
    }

    /// Applies a reply's served model as the model in use. A read started before the
    /// reply could carry the model from before a switch, so it is dropped; when that
    /// drops a read, or the model changed, one quiet read follows.
    func applyServed(_ tag: String) {
        let refetch = tag != active || catalogReadsInFlight > 0
        catalogToken += 1
        active = tag
        if refetch {
            Task { [weak self] in await self?.refreshCatalog(reportsFailure: false) }
        }
    }

    /// Sends one active-model change and re-reads what it did.
    private func setActive(_ name: String) async {
        errorMessage = nil
        phase = .switching
        defer { phase = .idle }
        do {
            active = try await service.setActive(name)
        } catch {
            report(error)
            // The server may have switched before the answer was lost: show what it uses.
            await refreshCatalog(reportsFailure: false)
            return
        }
        // The pin loaded the model resident, so the residency the pane shows is stale
        // the moment the switch lands.
        await refreshCatalog()
    }

    // MARK: - Downloading

    /// Starts downloading a model, if nothing is downloading already.
    ///
    /// One at a time on purpose: two concurrent multi-gigabyte pulls would compete for
    /// the same disk and the same one-row progress display, and neither would finish
    /// sooner for it.
    ///
    /// - Parameter tag: The backend tag to download.
    public func startDownload(_ tag: String) {
        let resolved = tag.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !resolved.isEmpty, downloadTask == nil else {
            return
        }
        errorMessage = nil
        download = ModelDownload(tag: resolved)
        downloadTask = Task { [weak self] in
            await self?.runDownload(resolved)
            self?.downloadTask = nil
        }
    }

    /// Stops the running download.
    ///
    /// Abandoning the stream tears the HTTP read down, which stops the transfer on the
    /// orchestrator side rather than leaving it running with nobody watching.
    public func cancelDownload() {
        guard download?.isRunning == true else {
            return
        }
        downloadTask?.cancel()
    }

    /// Clears a download row that has ended. A running one stays.
    public func dismissDownload() {
        guard download?.isRunning == false else {
            return
        }
        download = nil
    }

    /// Drains one download's progress and settles how it ended.
    private func runDownload(_ tag: String) async {
        do {
            for try await progress in service.pull(tag) {
                download?.apply(progress)
                if progress.isFailure {
                    finishDownload(.failed, message: progress.error ?? "The download failed.")
                    return
                }
                if progress.isComplete {
                    finishDownload(.finished)
                    // The model is on disk now, so the picker has to show it without
                    // the human going looking for a refresh button.
                    await refreshCatalog()
                    return
                }
            }
        } catch is CancellationError {
            finishDownload(.cancelled)
            return
        } catch {
            finishDownload(.failed, message: describeWorkspaceError(error))
            return
        }
        // The stream ended with no terminal line. A cancel is the benign version of
        // that (the read was torn down deliberately); anything else left a partial
        // model behind, and calling it finished would point at a row that is not there.
        if Task.isCancelled {
            finishDownload(.cancelled)
        } else {
            finishDownload(.failed, message: "The download of \(tag) stopped before it finished.")
        }
    }

    /// Settles a download's end state, and reports it when it is worth reporting.
    ///
    /// A cancel carries no message: the human stopped it, and an error banner for
    /// their own action reads as a fault.
    private func finishDownload(_ state: ModelDownload.State, message: String? = nil) {
        download?.state = state
        if let message {
            errorMessage = message
        }
    }

    // MARK: - Evaluating

    /// The default think modes a run scores. Voice reasoning runs `think: false`
    /// unconditionally (see `CLAUDE.md`), so `off` is what the mac-app exercises.
    static let defaultEvalThink = ["off"]
    /// Draws per task. Small enough that a run kicked off from the pane finishes in a
    /// reasonable time; the CLI is the tool for a wider sample.
    static let defaultEvalSamples = 5

    /// Starts an eval run against a model, if nothing is evaluating already.
    ///
    /// One at a time, for the same reason as a download: two concurrent runs would
    /// compete for the same model engine and the same one-row progress display.
    ///
    /// - Parameter tag: The backend tag to evaluate.
    public func startEval(_ tag: String) {
        let resolved = tag.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !resolved.isEmpty, evalTask == nil else {
            return
        }
        errorMessage = nil
        eval = ModelEval(tag: resolved)
        let request = EvalRunRequest(
            model: resolved,
            think: ModelsModel.defaultEvalThink,
            samples: ModelsModel.defaultEvalSamples,
            dimensions: nil
        )
        evalTask = Task { [weak self] in
            await self?.runEval(request)
            self?.evalTask = nil
        }
    }

    /// Stops the running eval.
    ///
    /// Abandoning the stream tears the HTTP read down, which stops the run on the
    /// orchestrator side rather than leaving it scoring with nobody watching.
    public func cancelEval() {
        guard eval?.isRunning == true else {
            return
        }
        evalTask?.cancel()
    }

    /// Clears an eval row that has ended. A running one stays.
    public func dismissEval() {
        guard eval?.isRunning == false else {
            return
        }
        eval = nil
    }

    /// Drains one eval run's progress and settles how it ended.
    private func runEval(_ request: EvalRunRequest) async {
        do {
            for try await event in service.evaluate(request) {
                switch event {
                case let .progress(progress):
                    eval?.apply(progress)
                case let .report(report):
                    finishEval(.finished(report))
                    // Show this Mac's saved verdict. A failed re-read stays quiet: the
                    // run succeeded, and a banner would read as the eval failing.
                    await refreshCatalog(reportsFailure: false)
                    return
                }
            }
        } catch is CancellationError {
            finishEval(.cancelled)
            return
        } catch {
            finishEval(.failed(describeWorkspaceError(error)), message: describeWorkspaceError(error))
            return
        }
        // The stream ended with no terminal report line. A cancel is the benign
        // version of that; anything else means the run never produced a result.
        if Task.isCancelled {
            finishEval(.cancelled)
        } else {
            finishEval(
                .failed("The eval of \(request.model) stopped before it finished."),
                message: "The eval of \(request.model) stopped before it finished."
            )
        }
    }

    /// Settles an eval run's end state, and reports it when it is worth reporting.
    ///
    /// A cancel carries no message: the human stopped it, and an error banner for
    /// their own action reads as a fault.
    private func finishEval(_ state: ModelEval.State, message: String? = nil) {
        eval?.state = state
        if let message {
            errorMessage = message
        }
    }

    // MARK: - Plumbing

    /// Re-reads the catalog, dropping a late answer, and re-points the selection.
    ///
    /// The selection is reconciled here rather than by each caller because every path
    /// that re-reads can change what is installed: a load, a switch, and above all a
    /// finished download, which is how the first model on a fresh mini arrives.
    ///
    /// - Parameter reportsFailure: Whether a failure sets `errorMessage`.
    /// - Returns: Whether this call's read is the one that landed.
    @discardableResult private func refreshCatalog(reportsFailure: Bool = true) async -> Bool {
        catalogToken += 1
        let token = catalogToken
        catalogReadsInFlight += 1
        defer { catalogReadsInFlight -= 1 }
        do {
            let catalog = try await service.catalog()
            // A newer read owns the surface now, and its rows must not be overwritten
            // by this late answer.
            guard token == catalogToken else {
                return false
            }
            installed = catalog.models.sorted { $0.name < $1.name }
            active = catalog.active
            recommended = catalog.recommended
            evaluationsURL = catalog.evaluationsURL
            loaded = catalog.loaded
            hasLoadedCatalog = true
            reconcileSelection()
            return true
        } catch {
            guard token == catalogToken else {
                return false
            }
            if reportsFailure {
                report(error)
            }
            return false
        }
    }

    /// Points the surface at something sensible after the catalog changed under it.
    ///
    /// A selection the new rows no longer carry falls back to the model in use, then
    /// to the recommended one, then to the first row. Landing on the one in use is the
    /// useful default: it is the model every turn is actually running on, and it always
    /// has a row (installed or not), so after a landed read that is where this lands.
    private func reconcileSelection() {
        let tags = rows.map(\.tag)
        for candidate in [selection, active, recommended] {
            if let candidate, tags.contains(candidate) {
                selection = candidate
                return
            }
        }
        selection = tags.first
    }

    /// Records a failure in words the pane can show.
    private func report(_ error: Error) {
        errorMessage = describeWorkspaceError(error)
    }
}
