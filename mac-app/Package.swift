// swift-tools-version: 5.9
// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

// The Swift package for the SOTTO macOS menu-bar supervisor.
//
// Layout:
//   SottoMenuBar   the SwiftUI MenuBarExtra executable (the app shell)
//   TransportClient a placeholder control client for the iroh sidecar's local socket
//   Supervisor      a placeholder manager for the native services (Ollama, Parakeet, ...)
//   Packaging       the app-bundle manifest (Info.plist) rendered for distribution
//   sotto-package   a CLI that emits the Info.plist for scripts/package.sh
//
// Minimum deployment target and Swift tools version are documented in README.md.
// The app bundle identifier is com.doyled-it.sotto.macapp (see README.md).
import PackageDescription

let package = Package(
    name: "SottoMacApp",
    platforms: [
        .macOS(.v14),
    ],
    targets: [
        .executableTarget(
            name: "SottoMenuBar",
            dependencies: ["TransportClient", "Supervisor"]
        ),
        .target(name: "TransportClient"),
        .target(name: "Supervisor"),
        .target(name: "Packaging"),
        .executableTarget(
            name: "sotto-package",
            dependencies: ["Packaging"]
        ),
        .testTarget(
            name: "TransportClientTests",
            dependencies: ["TransportClient"]
        ),
        .testTarget(
            name: "SupervisorTests",
            dependencies: ["Supervisor"]
        ),
        .testTarget(
            name: "PackagingTests",
            dependencies: ["Packaging"]
        ),
    ]
)
