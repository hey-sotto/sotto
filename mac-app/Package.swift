// swift-tools-version: 5.9
// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

// The Swift package for the sotto macOS menu-bar supervisor.
//
// Layout:
//   SottoMenuBar   the SwiftUI MenuBarExtra executable (the app shell)
//   TransportClient the control client for the iroh sidecar's local socket
//   OrchestratorClient the HTTP + SSE data-plane client for the orchestrator
//   Pairing         the SAS pairing UI (QR ticket, SAS compare) over TransportClient
//   Supervisor      a placeholder manager for the native services (Ollama, the recognizer, ...)
//   Packaging       the app-bundle manifest (Info.plist) rendered for distribution
//   Updater         the signed self-update mechanism (appcast, verify, install)
//   sotto-package   a CLI that emits the Info.plist and the appcast for scripts/package.sh
//
// Minimum deployment target and Swift tools version are documented in README.md.
// The app bundle identifier is com.doyled-it.sotto.macapp (see README.md).
import PackageDescription

let package = Package(
    name: "SottoMacApp",
    platforms: [
        .macOS(.v14),
    ],
    products: [
        // Exposing the SwiftUI layers as library products makes Xcode auto-create a
        // shared scheme for each. Previewing a view under its own library scheme avoids
        // Xcode's "executable target needs ENABLE_DEBUG_DYLIB" error, which fires when the
        // whole-package scheme (which builds the SottoMenuBar executable) is selected.
        .library(name: "SottoDesign", targets: ["SottoDesign"]),
        .library(name: "Pairing", targets: ["Pairing"]),
        .library(name: "SottoWorkspace", targets: ["SottoWorkspace"]),
    ],
    targets: [
        .executableTarget(
            name: "SottoMenuBar",
            dependencies: [
                "TransportClient",
                "OrchestratorClient",
                "Pairing",
                "Supervisor",
                "SottoDesign",
                "SottoWorkspace",
            ]
        ),
        .target(name: "TransportClient"),
        .target(
            name: "OrchestratorClient",
            dependencies: ["TransportClient"]
        ),
        .target(
            name: "Pairing",
            dependencies: ["TransportClient", "SottoDesign"]
        ),
        .target(
            name: "Supervisor",
            dependencies: ["TransportClient"]
        ),
        .target(name: "Packaging"),
        .target(name: "Updater"),
        .target(
            name: "SottoDesign",
            dependencies: ["Supervisor"],
            resources: [.process("Resources/Fonts")]
        ),
        .target(
            name: "SottoWorkspace",
            dependencies: ["SottoDesign", "Supervisor", "OrchestratorClient", "Updater", "TransportClient"]
        ),
        .executableTarget(
            name: "sotto-package",
            dependencies: ["Packaging", "Updater"]
        ),
        .testTarget(
            name: "TransportClientTests",
            dependencies: ["TransportClient"]
        ),
        .testTarget(
            name: "OrchestratorClientTests",
            dependencies: ["OrchestratorClient", "TransportClient"]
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
            dependencies: ["Packaging", "Updater", "sotto-package"]
        ),
        .testTarget(
            name: "UpdaterTests",
            dependencies: ["Updater"]
        ),
        .testTarget(
            name: "SottoDesignTests",
            dependencies: ["SottoDesign"]
        ),
        .testTarget(
            name: "SottoWorkspaceTests",
            dependencies: ["SottoWorkspace", "OrchestratorClient", "Updater", "TransportClient"]
        ),
    ]
)
