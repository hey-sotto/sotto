// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// The metadata that describes the SOTTO macOS app bundle.
///
/// A manifest is the single source of truth for the `.app` bundle's `Info.plist`.
/// `scripts/package.sh` renders it (via the `sotto-package` CLI) into
/// `Contents/Info.plist` when it assembles the bundle, so the identity here and the
/// identity a user sees in Finder never drift.
public struct BundleManifest: Sendable, Equatable {
    /// The bundle's base name; the `.app` is named `<bundleName>.app` (CFBundleName).
    public let bundleName: String
    /// The user-facing name shown in Finder and the menu bar (CFBundleDisplayName).
    public let displayName: String
    /// The reverse-DNS bundle identifier (CFBundleIdentifier).
    public let bundleIdentifier: String
    /// The executable file inside `Contents/MacOS/` (CFBundleExecutable). It must match
    /// the SwiftPM product name copied into the bundle.
    public let executableName: String
    /// The marketing version shown to users (CFBundleShortVersionString), sourced from
    /// the top-level `VERSION` file.
    public let shortVersion: String
    /// The build version (CFBundleVersion). SOTTO reuses the marketing version.
    public let bundleVersion: String
    /// The minimum macOS this bundle runs on (LSMinimumSystemVersion).
    public let minimumSystemVersion: String
    /// Whether the app is a dock-less menu-bar agent (LSUIElement). SOTTO ships as a
    /// regular Dock app with a menu-bar companion, so this is a general capability of
    /// `BundleManifest`, not something SOTTO's own manifest turns on.
    public let isMenuBarAgent: Bool
    /// The base name (without extension) of the `.icns` in `Contents/Resources` that
    /// Finder and the Dock show (CFBundleIconFile). Nil emits no icon key, leaving the
    /// generic bundle icon. `scripts/package.sh` copies `Resources/AppIcon.icns` into the
    /// bundle to match SOTTO's value.
    public let iconFile: String?

    /// Creates a bundle manifest.
    ///
    /// Arguments:
    ///     bundleName: The bundle's base name; the `.app` is `<bundleName>.app`.
    ///     displayName: The user-facing name (CFBundleDisplayName).
    ///     bundleIdentifier: The reverse-DNS identifier (CFBundleIdentifier).
    ///     executableName: The executable inside `Contents/MacOS/`.
    ///     shortVersion: The marketing version (CFBundleShortVersionString).
    ///     bundleVersion: The build version (CFBundleVersion).
    ///     minimumSystemVersion: The minimum macOS (LSMinimumSystemVersion).
    ///     isMenuBarAgent: Whether the app is a dock-less menu-bar agent
    ///         (LSUIElement). SOTTO's own manifest sets this to false.
    ///     iconFile: The base name of the bundle's `.icns` (CFBundleIconFile), or nil for
    ///         no icon. Defaults to nil so existing callers are unaffected.
    public init(
        bundleName: String,
        displayName: String,
        bundleIdentifier: String,
        executableName: String,
        shortVersion: String,
        bundleVersion: String,
        minimumSystemVersion: String,
        isMenuBarAgent: Bool,
        iconFile: String? = nil
    ) {
        self.bundleName = bundleName
        self.displayName = displayName
        self.bundleIdentifier = bundleIdentifier
        self.executableName = executableName
        self.shortVersion = shortVersion
        self.bundleVersion = bundleVersion
        self.minimumSystemVersion = minimumSystemVersion
        self.isMenuBarAgent = isMenuBarAgent
        self.iconFile = iconFile
    }

    /// The name of the assembled bundle directory, for example `Sotto.app`.
    public var appBundleName: String {
        "\(bundleName).app"
    }

    /// Renders the bundle's `Info.plist` as a UTF-8 XML property list.
    ///
    /// Keys are emitted in a fixed order so the output is deterministic across builds
    /// (nicer diffs and stable test assertions). The result parses cleanly with
    /// `PropertyListSerialization`, with `LSUIElement` typed as a boolean.
    ///
    /// Returns: The `Info.plist` contents, terminated by a trailing newline.
    public func infoPlist() -> String {
        var entries: [(key: String, value: String)] = [
            ("CFBundleDevelopmentRegion", stringElement("en")),
            ("CFBundleDisplayName", stringElement(displayName)),
            ("CFBundleExecutable", stringElement(executableName)),
        ]
        if let iconFile {
            // CFBundleIconFile sorts between Executable and Identifier; keep the fixed
            // key order so the rendered plist stays deterministic.
            entries.append(("CFBundleIconFile", stringElement(iconFile)))
        }
        entries += [
            ("CFBundleIdentifier", stringElement(bundleIdentifier)),
            ("CFBundleInfoDictionaryVersion", stringElement("6.0")),
            ("CFBundleName", stringElement(bundleName)),
            ("CFBundlePackageType", stringElement("APPL")),
            ("CFBundleShortVersionString", stringElement(shortVersion)),
            ("CFBundleVersion", stringElement(bundleVersion)),
            ("LSMinimumSystemVersion", stringElement(minimumSystemVersion)),
            ("LSUIElement", boolElement(isMenuBarAgent)),
            ("NSHighResolutionCapable", boolElement(true)),
        ]

        var lines = [
            #"<?xml version="1.0" encoding="UTF-8"?>"#,
            #"<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "#
                + #""http://www.apple.com/DTDs/PropertyList-1.0.dtd">"#,
            #"<plist version="1.0">"#,
            "<dict>",
        ]
        for entry in entries {
            lines.append("\t<key>\(entry.key)</key>")
            lines.append("\t\(entry.value)")
        }
        lines.append("</dict>")
        lines.append("</plist>")
        return lines.joined(separator: "\n") + "\n"
    }

    private func stringElement(_ value: String) -> String {
        "<string>\(Self.escapeXML(value))</string>"
    }

    private func boolElement(_ value: Bool) -> String {
        value ? "<true/>" : "<false/>"
    }

    /// Escapes the XML metacharacters that would otherwise break a plist string.
    private static func escapeXML(_ value: String) -> String {
        value
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
    }
}

/// SOTTO's fixed app-bundle identity, independent of the release version.
///
/// This is the single source of truth for the names the packaging pipeline uses. Both
/// the rendered `Info.plist` (via `BundleManifest.sotto(version:)`) and
/// `scripts/package.sh` (via the `sotto-package` CLI) read from here, so the copied
/// binary's name, the `.app` directory name, and `CFBundleExecutable` cannot drift.
public enum SottoIdentity {
    /// The bundle's base name; the `.app` is `Sotto.app`.
    public static let bundleName = "Sotto"
    /// The user-facing name shown in Finder and the menu bar.
    public static let displayName = "Sotto"
    /// The reverse-DNS bundle identifier.
    public static let bundleIdentifier = "com.doyled-it.sotto.macapp"
    /// The executable inside `Contents/MacOS/`; matches the SwiftPM product name.
    public static let executableName = "SottoMenuBar"
    /// The base name of the app icon (`Contents/Resources/AppIcon.icns`), copied into the
    /// bundle by `scripts/package.sh` from `mac-app/Resources/AppIcon.icns`.
    public static let iconFile = "AppIcon"
    /// The minimum macOS, matching `platforms: [.macOS(.v14)]` in `Package.swift`.
    public static let minimumSystemVersion = "14.0"
    /// The assembled bundle directory name, for example `Sotto.app`.
    public static var appBundleName: String {
        "\(bundleName).app"
    }
}

public extension BundleManifest {
    /// The manifest for SOTTO's menu-bar supervisor.
    ///
    /// Identity comes from `SottoIdentity`: bundle identifier
    /// `com.doyled-it.sotto.macapp`, the `SottoMenuBar` executable, and a macOS 14
    /// floor. SOTTO is a regular Dock app that also shows a menu-bar item, so it is not
    /// a dock-less agent. Only the version varies per build.
    ///
    /// Arguments:
    ///     version: The marketing and build version, from the top-level `VERSION` file.
    ///
    /// Returns: The SOTTO app-bundle manifest for `version`.
    static func sotto(version: String) -> BundleManifest {
        BundleManifest(
            bundleName: SottoIdentity.bundleName,
            displayName: SottoIdentity.displayName,
            bundleIdentifier: SottoIdentity.bundleIdentifier,
            executableName: SottoIdentity.executableName,
            shortVersion: version,
            bundleVersion: version,
            minimumSystemVersion: SottoIdentity.minimumSystemVersion,
            isMenuBarAgent: false,
            iconFile: SottoIdentity.iconFile
        )
    }
}
