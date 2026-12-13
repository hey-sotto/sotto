// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
import Supervisor

/// Checks whether this Mac can actually run the appliance.
///
/// A protocol so first-run onboarding is driven in the unit gate with no Ollama, no
/// bundled binaries, and no network.
public protocol DependencyProbing: Sendable {
    /// Checks every dependency, in `DependencyID.allCases` order.
    func probe() async -> DependencyReport
}

/// The real probe: binaries resolved the way the supervisor resolves them, models read
/// from the model engine.
///
/// Binary presence goes through `ExecutableLocator` rather than a `PATH` lookup, so a
/// green check means the runner can launch that exact file. The model list is a closure
/// because the engine has to be up to answer it: an unreachable engine is reported as
/// `unknown`, not as "no models", which would send the operator off to re-download
/// weights they already have.
public struct NativeDependencyProbe: DependencyProbing {
    private let locator: ExecutableLocator
    private let installedModels: @Sendable () async throws -> [String]
    private let engineStatus: (@Sendable () async -> EngineStatus)?
    private let savedSearxngURL: @Sendable () -> String
    private let searxng: SearxngProbing?

    /// Creates a probe.
    ///
    /// - Parameters:
    ///   - locator: Resolves helper binaries. Defaults to the runner's trusted list.
    ///   - installedModels: Lists the model tags the engine has pulled.
    ///   - engineStatus: Compares the engine with the pinned version, or nil to skip it.
    ///   - savedSearxngURL: The saved SearXNG URL, read fresh on every probe.
    ///   - searxng: Looks for a local SearXNG, or nil to never look. Only used while the
    ///     saved URL is empty, because the probe sends a real query upstream.
    public init(
        locator: ExecutableLocator = ExecutableLocator(),
        installedModels: @escaping @Sendable () async throws -> [String],
        engineStatus: (@Sendable () async -> EngineStatus)? = nil,
        savedSearxngURL: @escaping @Sendable () -> String = { "" },
        searxng: SearxngProbing? = nil
    ) {
        self.locator = locator
        self.installedModels = installedModels
        self.engineStatus = engineStatus
        self.savedSearxngURL = savedSearxngURL
        self.searxng = searxng
    }

    /// Creates a probe that reads the model list from native Ollama's own API.
    ///
    /// Deliberately Ollama rather than the orchestrator's `/v1/models`: during a first
    /// run the brain is usually not up yet, and the peer identity that endpoint needs
    /// comes from a sidecar that is not up either.
    ///
    /// - Parameters:
    ///   - configuration: Where the engine is, so a moved port still resolves.
    ///   - locator: Resolves helper binaries. Defaults to the runner's trusted list.
    ///   - session: The URL session used for the model list.
    ///   - pin: The pinned engine version. Defaults to the one in the app bundle, if any.
    ///   - searxng: Finds a local SearXNG while none is saved.
    public static func live(
        configuration: ServiceConfiguration = .defaults,
        locator: ExecutableLocator = ExecutableLocator(),
        session: URLSession = .shared,
        pin: EngineVersion? = EnginePin.read(),
        searxng: SearxngProbing? = NativeSearxngProbe()
    ) -> NativeDependencyProbe {
        let checker = EngineChecker(
            locator: locator, authority: configuration.ollamaAuthority, pin: pin
        )
        return NativeDependencyProbe(
            locator: locator,
            installedModels: liveInstalledModels(configuration: configuration, session: session),
            engineStatus: { await checker.check(.firstRun) },
            savedSearxngURL: { UserDefaultsSettingsStore().load().searxngURL },
            searxng: searxng
        )
    }

    /// Reads the tags the engine has pulled from its own `GET /api/tags`.
    ///
    /// Shared by the dependency probe and the first-run model step. Throws when the engine
    /// does not answer, which callers read as unknown rather than as "no models".
    public static func liveInstalledModels(
        configuration: ServiceConfiguration = .defaults,
        session: URLSession = .shared
    ) -> @Sendable () async throws -> [String] {
        let url = URL(string: "http://\(configuration.ollamaAuthority)/api/tags")
        return {
            guard let url else {
                return []
            }
            let (data, _) = try await session.data(from: url)
            return try JSONDecoder().decode(OllamaTagList.self, from: data).models.map(\.name)
        }
    }

    public func probe() async -> DependencyReport {
        var ollama = binaryCheck(.ollama, executable: "ollama")
        if let engineStatus {
            ollama = await ollama.withEngine(engineStatus())
        }
        var checks = [
            ollama,
            binaryCheck(.orchestrator, executable: "sotto-orchestrator"),
            binaryCheck(.sidecar, executable: "sotto-sidecar"),
        ]
        await checks.append(modelCheck())
        await checks.append(webSearchCheck())
        return DependencyReport(checks: checks)
    }

    /// Whether one helper is installed where the runner would look for it.
    private func binaryCheck(_ id: DependencyID, executable: String) -> DependencyCheck {
        guard let url = locator.locate(executable) else {
            return DependencyCheck(id: id, status: .missing, detail: "\(executable) was not found.")
        }
        return DependencyCheck(id: id, status: .satisfied, detail: url.path)
    }

    /// Whether web search is set up: a saved URL counts without a probe, an empty one looks.
    private func webSearchCheck() async -> DependencyCheck {
        let saved = savedSearxngURL().trimmingCharacters(in: .whitespacesAndNewlines)
        if !saved.isEmpty {
            return DependencyCheck(id: .webSearch, status: .satisfied, detail: saved)
        }
        if let found = await searxng?.detect() {
            return DependencyCheck(id: .webSearch, status: .satisfied, detail: "found at \(found.absoluteString)")
        }
        return DependencyCheck(id: .webSearch, status: .missing, detail: "No SearXNG answered on this Mac.")
    }

    /// Whether the engine has at least one model pulled.
    private func modelCheck() async -> DependencyCheck {
        do {
            let models = try await installedModels()
            guard let first = models.first else {
                return DependencyCheck(id: .model, status: .missing, detail: "No models are downloaded yet.")
            }
            let extra = models.count - 1
            let detail = extra > 0 ? "\(first) and \(extra) more" : first
            return DependencyCheck(id: .model, status: .satisfied, detail: detail)
        } catch {
            return DependencyCheck(
                id: .model,
                status: .unknown,
                detail: "The model engine is not answering yet, so its models could not be listed."
            )
        }
    }
}

/// The `GET /api/tags` shape, which is all this probe needs from Ollama.
private struct OllamaTagList: Decodable {
    struct Entry: Decodable {
        let name: String
    }

    let models: [Entry]
}
