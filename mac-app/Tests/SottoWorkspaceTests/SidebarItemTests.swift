// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@testable import SottoWorkspace
import Testing

@Suite("Sidebar model")
struct SidebarItemTests {
    @Test("all six destinations exist in intended order")
    func order() {
        #expect(SidebarItem.allCases == [.chats, .projects, .memory, .services, .devices, .settings])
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
        #expect(SidebarGroup.system.items == [.services, .devices, .settings])
    }
}
