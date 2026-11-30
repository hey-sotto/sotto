// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Combine
import Foundation

/// One step of the guided first run, in order.
public enum OnboardingStep: String, Sendable, CaseIterable, Identifiable {
    /// What Sotto is, and what this Mac is about to become.
    case welcome
    /// What is installed, what is missing, and how to fix it.
    case dependencies
    /// Which model Sotto uses, and getting it onto this Mac.
    case model
    /// Whether the appliance comes up on its own at login.
    case launch
    /// Pairing the phone that will actually talk to it.
    case pairing
    /// Done, with the one thing to do next.
    case ready

    public var id: String {
        rawValue
    }

    /// The step heading.
    public var title: String {
        switch self {
        case .welcome: "Welcome to Sotto"
        case .dependencies: "What this Mac needs"
        case .model: "Choose a model"
        case .launch: "Always on"
        case .pairing: "Pair your phone"
        case .ready: "You are set"
        }
    }

    /// One or two lines under the heading.
    public var blurb: String {
        switch self {
        case .welcome:
            "This Mac becomes the brain. Nothing you say leaves it, and no third party ever sees it."
        case .dependencies:
            "Sotto runs the model engine, the brain, and the encrypted link as local services."
        case .model:
            "Sotto answers with one model that runs on this Mac. The recommended one is ready to go."
        case .launch:
            "The brain answers only while it is running, so most people have it start at login."
        case .pairing:
            "Your phone dials this Mac by its public key. Pairing shows a code on both screens."
        case .ready:
            "Start the services from the Services section whenever you want to talk."
        }
    }
}

/// Whether this Mac has been through the first run.
///
/// Its own seam, separate from the settings store: it is not a preference the operator
/// edits, it is a fact about this install.
public protocol OnboardingStateStore: Sendable {
    /// Whether onboarding has been completed (or deliberately skipped).
    func hasCompletedOnboarding() -> Bool

    /// Records that onboarding is done.
    func setCompletedOnboarding(_ completed: Bool)
}

/// The real store, over `UserDefaults`.
///
/// `@unchecked Sendable` for the same reason `UserDefaultsSettingsStore` is: the SDK
/// does not mark `UserDefaults` `Sendable`, and it is documented as thread-safe.
public struct UserDefaultsOnboardingStore: OnboardingStateStore, @unchecked Sendable {
    private let defaults: UserDefaults
    private static let key = "hasCompletedOnboarding"

    /// Creates a store.
    ///
    /// - Parameter defaults: The defaults database. Defaults to the standard one.
    public init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    public func hasCompletedOnboarding() -> Bool {
        defaults.bool(forKey: Self.key)
    }

    public func setCompletedOnboarding(_ completed: Bool) {
        defaults.set(completed, forKey: Self.key)
    }
}

/// The view model behind the guided first run: which step is on screen, what the Mac is
/// missing, and whether the operator has seen enough to move on.
///
/// The walkthrough stops on a missing dependency rather than marching to a "you are all
/// set" screen that is not true, but it never traps: `continueAnyway` moves on once the
/// operator has read what is missing, and `skip` ends the whole thing. An `unknown`
/// check is not blocking, because the usual cause is a service that is simply not
/// running yet.
@MainActor
public final class OnboardingModel: ObservableObject {
    /// Whether the walkthrough is on screen.
    @Published public private(set) var isPresented = false
    /// The step being shown.
    @Published public private(set) var step: OnboardingStep = .welcome
    /// The last dependency check, or nil before the first one finishes.
    @Published public private(set) var report: DependencyReport?
    /// Whether a check is running.
    @Published public private(set) var isChecking = false

    private let probe: DependencyProbing
    private let store: OnboardingStateStore
    /// The model step's own model (its view reads the engine on appearing), or nil when the
    /// app has no engine to ask (a preview),
    /// in which case the step lets the operator through.
    public let choice: ModelChoiceModel?
    private var choiceChange: AnyCancellable?
    /// A reason the model step cannot be left that the model step's view reports, or nil.
    ///
    /// The proxy fields live in the settings model; the view hands the walkthrough their
    /// validation so Continue cannot move past a proxy that would be dropped.
    @Published public var modelStepBlocker: String?
    /// Set once the operator chooses to move past a dependency they were told about.
    ///
    /// Published even though it is private: `canAdvance` reads it, so the Continue
    /// button only re-enables if changing it announces a change.
    @Published private var didOverrideDependencies = false

    /// Creates the model over its seams.
    ///
    /// - Parameters:
    ///   - probe: Checks what this Mac has installed.
    ///   - store: Remembers whether the first run is done.
    ///   - choice: The model step's model, or nil to pass through it.
    public init(probe: DependencyProbing, store: OnboardingStateStore, choice: ModelChoiceModel? = nil) {
        self.probe = probe
        self.store = store
        self.choice = choice
        // The footer's Continue reads `canAdvance`, which depends on the choice model.
        choiceChange = choice?.objectWillChange.sink { [weak self] _ in
            self?.objectWillChange.send()
        }
    }

    /// Presents the walkthrough if this Mac has never been through it.
    ///
    /// Safe to call on every launch: a completed install is left alone, and nothing is
    /// probed in that case either.
    public func start() async {
        guard !store.hasCompletedOnboarding() else {
            return
        }
        await present()
    }

    /// Presents the walkthrough from the top, however this Mac answered last time.
    ///
    /// This is the Settings entry point, so an operator who skipped can come back.
    public func reopen() async {
        await present()
    }

    /// Re-runs the dependency check, picking up whatever was just installed.
    public func refresh() async {
        isChecking = true
        report = await probe.probe()
        isChecking = false
    }

    /// Whether the current step can be left for the next one.
    public var canAdvance: Bool {
        switch step {
        case .ready: false
        case .dependencies: didOverrideDependencies || report?.blocking.isEmpty == true
        case .model: (choice?.canAdvance ?? true) && modelStepBlocker == nil
        default: true
        }
    }

    /// Moves on, if the current step allows it.
    public func advance() {
        guard canAdvance, let next = Self.step(after: step) else {
            return
        }
        // Leaving the model step records the choice where the orchestrator reads it. A
        // failed write keeps the operator here with the reason, rather than moving on to a
        // brain that would start on some other model.
        if step == .model, choice?.commit() == false {
            return
        }
        step = next
    }

    /// Goes back a step. The first step has nothing behind it.
    public func back() {
        guard let previous = Self.step(before: step) else {
            return
        }
        step = previous
    }

    /// Moves past the dependency step having read what is missing.
    ///
    /// Deliberately explicit: the operator may be about to install the missing piece in
    /// another window, and blocking them until they do would be the wrong call for a
    /// walkthrough they can reopen at any time.
    public func continueAnyway() {
        didOverrideDependencies = true
    }

    /// Ends the walkthrough, recording that this Mac has been set up.
    public func finish() {
        store.setCompletedOnboarding(true)
        isPresented = false
    }

    /// Ends the walkthrough early. Recorded as done, so it does not reappear at every
    /// launch; the operator reopens it from Settings.
    public func skip() {
        finish()
    }

    /// Opens on the first step and checks the Mac.
    private func present() async {
        step = .welcome
        didOverrideDependencies = false
        isPresented = true
        await refresh()
    }

    private static func step(after step: OnboardingStep) -> OnboardingStep? {
        let steps = OnboardingStep.allCases
        guard let index = steps.firstIndex(of: step), index + 1 < steps.count else {
            return nil
        }
        return steps[index + 1]
    }

    private static func step(before step: OnboardingStep) -> OnboardingStep? {
        let steps = OnboardingStep.allCases
        guard let index = steps.firstIndex(of: step), index > 0 else {
            return nil
        }
        return steps[index - 1]
    }
}
