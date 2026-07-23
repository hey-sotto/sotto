// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import SottoDesign
import Supervisor
import SwiftUI
import Testing

@Suite("Presentation mapping")
struct PresentationTests {
    @Test("health maps to the right accent color")
    func healthColors() {
        #expect(HealthPresentation(for: .healthy).accent == SottoColor.teal)
        #expect(HealthPresentation(for: .degraded).accent == SottoColor.amber)
        #expect(HealthPresentation(for: .failed).accent == SottoColor.peach)
        #expect(HealthPresentation(for: .idle).accent == SottoColor.slate)
    }

    @Test("healthy and working fleets animate; trouble and idle are still")
    func healthMotion() {
        #expect(HealthPresentation(for: .healthy).isAnimated == true)
        #expect(HealthPresentation(for: .degraded).isAnimated == true)
        #expect(HealthPresentation(for: .failed).isAnimated == false)
        #expect(HealthPresentation(for: .idle).isAnimated == false)
    }

    @Test("health carries a short editorial status line")
    func healthTitle() {
        #expect(HealthPresentation(for: .healthy).title == "All healthy")
        #expect(HealthPresentation(for: .idle).title == "Idle")
        #expect(HealthPresentation(for: .degraded).title == "Working")
        #expect(HealthPresentation(for: .failed).title == "Trouble")
    }

    @Test("service state maps to meter color and motion")
    func meterAppearance() {
        #expect(MeterAppearance(for: .running).color == SottoColor.teal)
        #expect(MeterAppearance(for: .running).isAnimated == true)
        #expect(MeterAppearance(for: .starting).color == SottoColor.amber)
        #expect(MeterAppearance(for: .starting).isAnimated == true)
        #expect(MeterAppearance(for: .stopped).color == SottoColor.slate)
        #expect(MeterAppearance(for: .stopped).isAnimated == false)
        #expect(MeterAppearance(for: .failed).color == SottoColor.peach)
        #expect(MeterAppearance(for: .failed).isAnimated == false)
    }

    @Test("stderr reads as trouble and stdout stays calm")
    func logStreamAppearance() {
        #expect(LogStreamAppearance(for: .stdout).color == SottoColor.mint)
        #expect(LogStreamAppearance(for: .stdout).isNotable == false)
        #expect(LogStreamAppearance(for: .stderr).color == SottoColor.peach)
        #expect(LogStreamAppearance(for: .stderr).isNotable == true)
    }
}
