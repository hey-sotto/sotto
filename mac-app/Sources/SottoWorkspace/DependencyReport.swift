// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
import Supervisor

/// One thing the appliance needs before it can answer a single turn.
public enum DependencyID: String, Sendable, CaseIterable, Identifiable {
    /// The model engine, which the supervisor launches and the brain dials.
    case ollama
    /// The bundled orchestrator binary.
    case orchestrator
    /// The bundled transport sidecar binary.
    case sidecar
    /// At least one model pulled, so a turn has something to run on.
    case model
    /// A local SearXNG, so the model can look things up online. Optional: never blocks.
    case webSearch

    public var id: String {
        rawValue
    }

    /// The row label.
    public var title: String {
        switch self {
        case .ollama: "Model engine (Ollama)"
        case .orchestrator: "Orchestrator"
        case .sidecar: "Transport (sidecar)"
        case .model: "A downloaded model"
        case .webSearch: "Web search (optional)"
        }
    }

    /// One line on what it is for.
    public var blurb: String {
        switch self {
        case .ollama: "Runs the model on this Mac's GPU."
        case .orchestrator: "The brain: the agent loop, tools, and memory."
        case .sidecar: "The encrypted link your phone dials."
        case .model: "The weights every answer is generated from."
        case .webSearch: "Lets the model look things up online. Needs a SearXNG on this Mac."
        }
    }

    /// What to do when it is missing, in one sentence.
    public var remedy: String {
        switch self {
        case .ollama:
            "Install Ollama from ollama.com, or with `brew install ollama`."
        case .orchestrator, .sidecar:
            "Reinstall sotto: this helper ships inside the app bundle."
        case .model:
            "Choose and download one in the next step."
        case .webSearch:
            "Optional. Set up SearXNG with the steps at "
                + "https://github.com/hey-sotto/sotto/tree/main/deploy/searxng, then check again."
        }
    }

    /// Whether the appliance runs fine without it, so a miss is neutral rather than a failure.
    public var isOptional: Bool {
        self == .webSearch
    }

    /// The SF Symbol for the row.
    public var systemImage: String {
        switch self {
        case .ollama: "cpu"
        case .orchestrator: "brain"
        case .sidecar: "point.3.connected.trianglepath.dotted"
        case .model: "shippingbox"
        case .webSearch: "magnifyingglass"
        }
    }
}

/// How one dependency looks right now.
public enum DependencyStatus: String, Sendable, Equatable {
    /// Found, and usable.
    case satisfied
    /// Definitely not there.
    case missing
    /// Could not be determined, for example a model list that needs a running engine.
    case unknown
}

/// The result of checking one dependency.
public struct DependencyCheck: Sendable, Equatable, Identifiable {
    /// Which dependency this is.
    public let id: DependencyID
    /// What the probe found.
    public let status: DependencyStatus
    /// Where it was found, or why the answer is what it is.
    public let detail: String
    /// For the model engine only: how its version compares with the one sotto is tested
    /// with. Never affects `status`, so a mismatch cannot block first run.
    public let engine: EngineStatus?

    /// Creates a check result.
    public init(id: DependencyID, status: DependencyStatus, detail: String, engine: EngineStatus? = nil) {
        self.id = id
        self.status = status
        self.detail = detail
        self.engine = engine
    }

    /// The row label.
    public var title: String {
        id.title
    }

    /// What to do about it when it is missing.
    public var remedy: String {
        id.remedy
    }

    /// What VoiceOver reads for the row: title, status, what the dependency is for, then the
    /// detail and the remedy when something is off. The blurb is spoken because the row hides
    /// its children from VoiceOver, and sighted users see it.
    public var accessibilitySummary: String {
        switch status {
        case .satisfied:
            "\(title), ready. \(id.blurb) \(detail)"
        case .missing:
            "\(title), \(id.isOptional ? "optional, not set up" : "missing"). \(id.blurb) \(detail) \(remedy)"
        case .unknown:
            "\(title), not checked yet. \(id.blurb) \(detail)"
        }
    }

    /// This check with the engine comparison attached.
    ///
    /// - Parameter engine: How the engine compares with the pin.
    func withEngine(_ engine: EngineStatus) -> DependencyCheck {
        DependencyCheck(id: id, status: status, detail: detail, engine: engine)
    }
}

/// Everything the first run found, in a fixed order.
public struct DependencyReport: Sendable, Equatable {
    /// One result per dependency, in `DependencyID.allCases` order.
    public let checks: [DependencyCheck]

    /// Creates a report.
    public init(checks: [DependencyCheck]) {
        self.checks = checks
    }

    /// The result for one dependency, or nil when it was not checked.
    ///
    /// - Parameter id: The dependency to look up.
    public func check(_ id: DependencyID) -> DependencyCheck? {
        checks.first { $0.id == id }
    }

    /// The dependencies known to be absent, which is what onboarding stops on.
    ///
    /// A missing optional dependency (web search) never blocks either.
    ///
    /// A missing model never blocks: the Model step after this one owns the download, and a
    /// fresh Ollama with no models is the normal first install.
    ///
    /// An `unknown` is deliberately not blocking: it usually means a service is simply
    /// not running yet, and refusing to move on would strand the operator on a check
    /// that only turns green after the fleet starts.
    public var blocking: [DependencyCheck] {
        checks.filter { $0.status == .missing && $0.id != .model && !$0.id.isOptional }
    }

    /// Whether every required dependency is satisfied. Optional ones are ignored.
    public var isSatisfied: Bool {
        checks.allSatisfy { $0.id.isOptional || $0.status == .satisfied }
    }
}
