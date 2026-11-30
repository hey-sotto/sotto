// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Combine
import Foundation
import OrchestratorClient
import Supervisor

/// The first-run model step: which model Sotto will use, and getting it onto this Mac.
///
/// The recommended tag comes from the packaged evaluation data and is handed in; this type
/// names no model. The step lists what the engine has pulled, preselects the recommended
/// model when it is there, and otherwise offers a download that starts only on an explicit
/// tap. An engine that does not answer is `unknown`, never "no models", and does not block.
@MainActor
public final class ModelChoiceModel: ObservableObject {
    /// The tags the engine has pulled, or nil when the engine did not answer.
    @Published public private(set) var installed: [String]?
    /// The model the operator is going with, or nil before one is chosen.
    @Published public private(set) var selection: String?
    /// The download in flight or just ended, or nil.
    @Published public private(set) var download: ModelDownload?
    /// The last failure, in words safe to show, or nil.
    @Published public private(set) var errorMessage: String?
    /// The tag of a download the operator just stopped, for a spoken confirmation, or nil.
    ///
    /// A stopped download leaves no row, so nothing else tells a screen reader it worked.
    @Published public private(set) var stoppedTag: String?
    /// Whether a first read of the engine has finished.
    @Published public private(set) var hasLoaded = false
    /// Whether the brain was answering when the engine was last read.
    ///
    /// The orchestrator reads the model pick once, at startup. A pick saved while it runs
    /// applies only after the model engine and brain restart, and the step says so.
    @Published public private(set) var brainIsRunning = false

    /// The recommended tag from the packaged evaluation data, or nil in a development build.
    public let recommended: String?

    private let readInstalled: @Sendable () async throws -> [String]
    private let readBrainRunning: @Sendable () async -> Bool
    /// Counts reads, so one that was overtaken by a newer read is dropped when it lands.
    private var loadGeneration = 0
    private let puller: EnginePulling
    private let picks: ModelPickStore
    private var downloadTask: Task<Void, Never>?

    /// Creates the model over its seams.
    ///
    /// - Parameters:
    ///   - recommended: The recommended tag, or nil when the build has none.
    ///   - installed: Lists the tags the engine has pulled. Throws when it does not answer.
    ///   - puller: Downloads a model into the engine.
    ///   - picks: Where the orchestrator reads the pick from.
    ///   - brainIsRunning: Whether the brain is answering. Defaults to no.
    public init(
        recommended: String?,
        installed: @escaping @Sendable () async throws -> [String],
        puller: EnginePulling,
        picks: ModelPickStore,
        brainIsRunning: @escaping @Sendable () async -> Bool = { false }
    ) {
        self.recommended = recommended
        readInstalled = installed
        readBrainRunning = brainIsRunning
        self.puller = puller
        self.picks = picks
    }

    /// The live model: the recommendation from the bundled evaluation data, the engine's own
    /// model list and pull route (the brain is not up during a first run), and the
    /// orchestrator's prefs file.
    ///
    /// - Parameter configuration: Where the engine and brain are. Read each time the step
    ///   asks, so a port changed in Settings after launch is followed.
    public static func live(configuration: @escaping @Sendable () -> ServiceConfiguration) -> ModelChoiceModel {
        ModelChoiceModel(
            recommended: ModelRecommendation.read(),
            installed: { try await NativeDependencyProbe.liveInstalledModels(configuration: configuration())() },
            puller: CurrentEnginePuller(configuration: configuration),
            picks: FileModelPickStore(),
            brainIsRunning: { await BrainHealth.isAnswering(port: configuration().orchestratorPort) }
        )
    }

    // MARK: - What the step shows

    /// Whether the engine did not answer, so its models are not known.
    public var isEngineUnknown: Bool {
        hasLoaded && installed == nil
    }

    /// Whether the recommended model is missing and Download should be offered.
    public var needsDownload: Bool {
        guard let recommended, let installed else {
            return false
        }
        if download?.state == .running || download?.state == .finished {
            return false
        }
        return !Self.contains(installed, recommended)
    }

    /// Whether the recommended model is on the engine.
    public var recommendedIsPulled: Bool {
        guard let recommended, let installed else {
            return false
        }
        return Self.contains(installed, recommended)
    }

    /// Whether the step can be left.
    ///
    /// Blocked only when the engine answered and nothing usable is chosen: no pulled model
    /// selected and no download started or finished. An unknown engine does not block.
    public var canAdvance: Bool {
        guard hasLoaded else {
            return false
        }
        if isEngineUnknown {
            return true
        }
        if download?.state == .running || download?.state == .finished {
            return true
        }
        if let selection, let installed {
            return Self.contains(installed, selection)
        }
        return false
    }

    /// Whether a tag is the recommended one, spelled either way.
    public func isRecommended(_ tag: String) -> Bool {
        Self.same(tag, recommended)
    }

    // MARK: - Actions

    /// Reads what the engine has and settles the preselection.
    ///
    /// A read that a newer one overtook is dropped. A download in flight or just finished
    /// stays the choice across a reload: the operator asked for it, and it is not in the
    /// engine's list until it lands.
    public func load() async {
        loadGeneration += 1
        let generation = loadGeneration
        let tags = try? await readInstalled()
        let running = await readBrainRunning()
        guard generation == loadGeneration else {
            return
        }
        installed = tags
        hasLoaded = true
        brainIsRunning = running
        guard let tags else {
            return
        }
        if let selection, Self.contains(tags, selection) || Self.same(selection, activeDownloadTag) {
            return
        }
        if let activeDownloadTag {
            selection = activeDownloadTag
            return
        }
        selection = nil
        if let current = picks.current(), let match = Self.match(tags, current) {
            selection = match
        } else if let recommended, let match = Self.match(tags, recommended) {
            selection = match
        }
    }

    /// The tag being downloaded or just downloaded, or nil.
    private var activeDownloadTag: String? {
        guard let download, download.state == .running || download.state == .finished else {
            return nil
        }
        return download.tag
    }

    /// Why Continue is held, in a line to show under the list, or nil when it is open.
    public var continueHint: String? {
        guard hasLoaded, !canAdvance else {
            return nil
        }
        if recommended == nil {
            if installed?.isEmpty ?? true {
                return "No models are on this Mac yet. Pull one with Ollama, then choose Check again."
            }
            return "Pick a model to continue."
        }
        return "Pick a model or download the recommended one to continue."
    }

    /// Chooses a model the engine has. A tag it does not have is ignored.
    public func select(_ tag: String) {
        guard let installed, Self.contains(installed, tag) else {
            return
        }
        selection = tag
        errorMessage = nil
    }

    /// Starts downloading the recommended model. Only an explicit tap calls this.
    ///
    /// One at a time, and only for a model the engine answered that it lacks.
    public func startDownload() {
        guard let recommended, installed != nil, downloadTask == nil,
              download?.state != .finished, !recommendedIsPulled
        else {
            return
        }
        errorMessage = nil
        stoppedTag = nil
        download = ModelDownload(tag: recommended)
        selection = recommended
        downloadTask = Task { [weak self] in
            await self?.runDownload(recommended)
            self?.downloadTask = nil
        }
    }

    /// Suspends until the download task, if any, has ended and its final state is set.
    func downloadEnded() async {
        await downloadTask?.value
    }

    /// Stops the running download.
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
        errorMessage = nil
    }

    /// Records the choice where the orchestrator reads it.
    ///
    /// The recommended model needs no pick: the orchestrator already starts on it. A pick
    /// is written only when it differs from what is on file, and clears a stale different
    /// one when the recommended model is chosen.
    ///
    /// - Returns: False when the write failed, with `errorMessage` set.
    public func commit() -> Bool {
        guard let selection else {
            return true
        }
        let target: String? = Self.same(selection, recommended) ? nil : selection
        guard picks.current() != target else {
            return true
        }
        do {
            try picks.save(target)
            return true
        } catch {
            errorMessage = "Could not save your choice. Check that this Mac's Sotto data folder is writable."
            return false
        }
    }

    // MARK: - Downloading

    private func runDownload(_ tag: String) async {
        do {
            for try await progress in puller.pull(tag) {
                download?.apply(progress)
                if progress.isFailure {
                    fail(progress.error ?? "The download failed.")
                    return
                }
                if progress.isComplete {
                    // Reload first, so a row that reads finished always comes with the
                    // installed list that includes the new model. The row stays running
                    // (and keeps the selection) until the read lands.
                    await load()
                    download?.state = .finished
                    return
                }
            }
        } catch is CancellationError {
            cancelled()
            return
        } catch {
            fail(describeWorkspaceError(error))
            return
        }
        // The stream ended without the terminal success line. A cancel is the benign
        // version; anything else left a partial model behind.
        if Task.isCancelled {
            cancelled()
        } else {
            fail("The download of \(tag) stopped before it finished.")
        }
    }

    private func fail(_ message: String) {
        download?.state = .failed
        selection = nil
        errorMessage = message
    }

    private func cancelled() {
        stoppedTag = download?.tag
        download = nil
        selection = nil
    }

    /// Whether two tags name one model. A bare name is how Ollama's `:latest` is spelled.
    private static func same(_ left: String, _ right: String?) -> Bool {
        guard let right else {
            return false
        }
        return ModelTag.canonical(left) == ModelTag.canonical(right)
    }

    /// The engine's own spelling of a tag it has, or nil.
    private static func match(_ tags: [String], _ tag: String) -> String? {
        tags.first { same($0, tag) }
    }

    /// Whether a tag is on the engine.
    private static func contains(_ tags: [String], _ tag: String) -> Bool {
        match(tags, tag) != nil
    }
}
