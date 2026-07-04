// swift-tools-version: 5.9
// The Swift package for the SOTTO macOS menu-bar supervisor.
//
// Layout:
//   SottoMenuBar   the SwiftUI MenuBarExtra executable (the app shell)
//   TransportClient a placeholder control client for the iroh sidecar's local socket
//   Supervisor      a placeholder manager for the native services (Ollama, Parakeet, ...)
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
        .testTarget(
            name: "TransportClientTests",
            dependencies: ["TransportClient"]
        ),
        .testTarget(
            name: "SupervisorTests",
            dependencies: ["Supervisor"]
        ),
    ]
)
