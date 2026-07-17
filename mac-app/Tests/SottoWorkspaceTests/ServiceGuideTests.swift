// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import SottoWorkspace
import Supervisor
import Testing

@Suite("Service guide")
struct ServiceGuideTests {
    @Test("every managed service has a non-empty summary")
    func everyServiceHasASummary() {
        for service in ManagedService.allCases {
            #expect(!ServiceGuide.summary(forID: service.rawValue).isEmpty)
        }
    }

    @Test("an unknown id yields an empty summary")
    func unknownIDIsEmpty() {
        #expect(ServiceGuide.summary(forID: "not-a-service").isEmpty)
    }

    @Test("the orchestrator summary names its model-engine dependency")
    func orchestratorMentionsModelEngine() {
        #expect(ServiceGuide.summary(forID: "orchestrator").contains("Model engine"))
    }
}
