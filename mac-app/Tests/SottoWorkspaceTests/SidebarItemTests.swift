// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import SottoWorkspace
import Testing

@Suite("Sidebar model")
struct SidebarItemTests {
    @Test("all seven destinations exist in intended order")
    func order() {
        #expect(SidebarItem.allCases == [.chats, .projects, .memory, .models, .services, .devices, .settings])
    }

    @Test("every item has a title and a symbol")
    func metadata() {
        for item in SidebarItem.allCases {
            #expect(!item.title.isEmpty)
            #expect(!item.systemImage.isEmpty)
        }
    }

    @Test("items are grouped into SOTTO and SYSTEM")
    func groups() {
        #expect(SidebarGroup.sotto.items == [.chats, .projects, .memory])
        // Models sits under SYSTEM, not SOTTO: it is about what the brain is running
        // on, next to the services that serve it, rather than about its content.
        #expect(SidebarGroup.system.items == [.models, .services, .devices, .settings])
    }
}
