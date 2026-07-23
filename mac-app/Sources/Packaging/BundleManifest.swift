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
    /// The icon resource in `Contents/Resources`, named without its `.icns` extension
    /// (CFBundleIconFile). `nil` omits the key, which is what a bundle with no icon
    /// wants: an empty CFBundleIconFile makes Finder show a broken generic icon.
    public let iconName: String?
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
    /// The HTTPS appcast the built app checks for releases (SOTTOUpdateFeedURL), or nil.
    /// Empty and nil both omit the key, which is what leaves a build with no updater.
    public let updateFeedURL: String?
    /// The base64 Ed25519 public key releases are signed with (SOTTOUpdatePublicEDKey),
    /// or nil. Only the public half is ever stamped into a bundle.
    public let updatePublicKey: String?

    /// Creates a bundle manifest.
    ///
    /// Arguments:
    ///     bundleName: The bundle's base name; the `.app` is `<bundleName>.app`.
    ///     displayName: The user-facing name (CFBundleDisplayName).
    ///     bundleIdentifier: The reverse-DNS identifier (CFBundleIdentifier).
    ///     executableName: The executable inside `Contents/MacOS/`.
    ///     iconName: The `Contents/Resources` icon resource without its `.icns`
    ///         extension (CFBundleIconFile), or nil to omit the key.
    ///     shortVersion: The marketing version (CFBundleShortVersionString).
    ///     bundleVersion: The build version (CFBundleVersion).
    ///     minimumSystemVersion: The minimum macOS (LSMinimumSystemVersion).
    ///     isMenuBarAgent: Whether the app is a dock-less menu-bar agent
    ///         (LSUIElement). SOTTO's own manifest sets this to false.
    ///     updateFeedURL: The HTTPS appcast URL, or nil for a build with no updater.
    ///     updatePublicKey: The base64 Ed25519 public key, or nil.
    public init(
        bundleName: String,
        displayName: String,
        bundleIdentifier: String,
        executableName: String,
        iconName: String? = nil,
        shortVersion: String,
        bundleVersion: String,
        minimumSystemVersion: String,
        isMenuBarAgent: Bool,
        updateFeedURL: String? = nil,
        updatePublicKey: String? = nil
    ) {
        self.bundleName = bundleName
        self.displayName = displayName
        self.bundleIdentifier = bundleIdentifier
        self.executableName = executableName
        self.iconName = iconName
        self.shortVersion = shortVersion
        self.bundleVersion = bundleVersion
        self.minimumSystemVersion = minimumSystemVersion
        self.isMenuBarAgent = isMenuBarAgent
        self.updateFeedURL = Self.nonEmpty(updateFeedURL)
        self.updatePublicKey = Self.nonEmpty(updatePublicKey)
    }

    /// A trimmed value, or nil when it is missing or blank.
    private static func nonEmpty(_ value: String?) -> String? {
        let trimmed = value?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return trimmed.isEmpty ? nil : trimmed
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
        if let updateFeedURL {
            entries.append(("SOTTOUpdateFeedURL", stringElement(updateFeedURL)))
        }
        if let updatePublicKey {
            entries.append(("SOTTOUpdatePublicEDKey", stringElement(updatePublicKey)))
        }
        if let iconName {
            // Keys stay in a fixed alphabetical order, so the icon lands between
            // CFBundleExecutable and CFBundleIdentifier.
            let index = entries.firstIndex { $0.key == "CFBundleIdentifier" } ?? entries.endIndex
            entries.insert(("CFBundleIconFile", stringElement(iconName)), at: index)
        }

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
    /// The icon resource's base name (CFBundleIconFile takes it without an extension).
    public static let iconName = "Sotto"
    /// The icon resource written to `Contents/Resources`, for example `Sotto.icns`.
    public static var iconFileName: String {
        "\(iconName).icns"
    }

    /// The staging directory `iconutil` converts, for example `Sotto.iconset`.
    public static var iconSetName: String {
        "\(iconName).iconset"
    }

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
    /// `com.doyled-it.sotto.macapp`, the `SottoMenuBar` executable, the `Sotto.icns`
    /// app icon, and a macOS 14 floor. SOTTO is a regular Dock app that also shows a
    /// menu-bar item, so it is not a dock-less agent. Only the version varies per build.
    ///
    /// The update feed and its signing key are not defaults: a build only checks for
    /// releases when whoever packaged it passed both, so a local `make package` bundle
    /// deliberately has no updater at all.
    ///
    /// Arguments:
    ///     version: The marketing and build version, from the top-level `VERSION` file.
    ///     updateFeedURL: The HTTPS appcast URL, or nil for a build with no updater.
    ///     updatePublicKey: The base64 Ed25519 public key releases are signed with.
    ///
    /// Returns: The SOTTO app-bundle manifest for `version`.
    static func sotto(
        version: String,
        updateFeedURL: String? = nil,
        updatePublicKey: String? = nil
    ) -> BundleManifest {
        BundleManifest(
            bundleName: SottoIdentity.bundleName,
            displayName: SottoIdentity.displayName,
            bundleIdentifier: SottoIdentity.bundleIdentifier,
            executableName: SottoIdentity.executableName,
            iconName: SottoIdentity.iconName,
            shortVersion: version,
            bundleVersion: version,
            minimumSystemVersion: SottoIdentity.minimumSystemVersion,
            isMenuBarAgent: false,
            updateFeedURL: updateFeedURL,
            updatePublicKey: updatePublicKey
        )
    }
}
