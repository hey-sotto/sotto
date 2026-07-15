// swift-tools-version: 5.9
// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

// The Swift package for the SOTTO macOS menu-bar supervisor.
//
// Layout:
//   SottoMenuBar   the SwiftUI MenuBarExtra executable (the app shell)
//   TransportClient the control client for the iroh sidecar's local socket
//   Pairing         the SAS pairing UI (QR ticket, SAS compare) over TransportClient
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
            dependencies: ["TransportClient", "Pairing", "Supervisor"]
        ),
        .target(name: "TransportClient"),
        .target(
            name: "Pairing",
            dependencies: ["TransportClient"]
        ),
        .target(
            name: "Supervisor",
            dependencies: ["TransportClient"]
        ),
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
            name: "PairingTests",
            dependencies: ["Pairing", "TransportClient"]
        ),
        .testTarget(
            name: "SupervisorTests",
            dependencies: ["Supervisor", "TransportClient"]
        ),
        .testTarget(
            name: "PackagingTests",
            dependencies: ["Packaging"]
        ),
    ]
)
