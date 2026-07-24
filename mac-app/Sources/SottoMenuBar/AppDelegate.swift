// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import AppKit
import Supervisor

/// Makes the app a regular Dock app and keeps it alive when the last window closes (the
/// menu-bar item persists, and the app is still supervising services). It also owns the
/// launch-time registration of the global panic hotkey (issue #313).
final class AppDelegate: NSObject, NSApplicationDelegate {
    /// The shared lock controller, handed over from the app's `init` so the launch-time
    /// panic hotkey drives the same instance the menu-bar panel renders.
    static var lockController: LockController?

    /// The global panic chord, held for the whole app lifetime so it is live from launch
    /// (not only after the menu-bar panel is first opened).
    private var panicHotKey: GlobalHotKey?

    func applicationDidFinishLaunching(_: Notification) {
        NSApp.setActivationPolicy(.regular)
        // Register the system-wide panic chord at launch, before the panel is ever opened,
        // so a duress lock never depends on the menu-bar popover having been instantiated.
        if let controller = Self.lockController {
            panicHotKey = GlobalHotKey { Task { @MainActor in await controller.lock() } }
        }
        // Closing the workspace window when "open at launch" is off is handled from the
        // window's own content (WindowConfigurator), which acts on the real window rather
        // than guessing it by title (the title is the section name, not a fixed string).
    }

    func applicationShouldTerminateAfterLastWindowClosed(_: NSApplication) -> Bool {
        false
    }
}
