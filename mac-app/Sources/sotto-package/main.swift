// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import Packaging

// sotto-package renders the app-bundle metadata for scripts/package.sh, so the bundle
// identity stays single-sourced in the Packaging library rather than being duplicated
// in shell. It is a build-time helper, not a shipped service.
//
// Usage:
//   sotto-package info-plist --version <x.y.z>   prints Info.plist to stdout
//   sotto-package app-name                        prints the .app directory name
//   sotto-package executable-name                 prints the Contents/MacOS/ binary name
//   sotto-package icon-file                       prints the Contents/Resources icon name
//   sotto-package iconset-name                    prints the .iconset staging directory name
//   sotto-package iconset --output <dir>          renders the .iconset for iconutil

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data("sotto-package: \(message)\n".utf8))
    exit(2)
}

func value(of flag: String, in arguments: [String]) -> String? {
    guard let index = arguments.firstIndex(of: flag), index + 1 < arguments.count else {
        return nil
    }
    return arguments[index + 1]
}

let arguments = Array(CommandLine.arguments.dropFirst())

switch arguments.first {
case "info-plist":
    guard let version = value(of: "--version", in: arguments), !version.isEmpty else {
        fail("--version is required")
    }
    print(BundleManifest.sotto(version: version).infoPlist(), terminator: "")
case "app-name":
    print(SottoIdentity.appBundleName)
case "executable-name":
    print(SottoIdentity.executableName)
case "icon-file":
    print(SottoIdentity.iconFileName)
case "iconset-name":
    print(SottoIdentity.iconSetName)
case "iconset":
    guard let output = value(of: "--output", in: arguments), !output.isEmpty else {
        fail("--output is required")
    }
    do {
        try AppIconSet.write(to: URL(fileURLWithPath: output))
    } catch {
        fail("could not write the iconset to \(output): \(error)")
    }
default:
    fail(
        "usage: sotto-package <info-plist --version <x.y.z> | app-name | executable-name"
            + " | icon-file | iconset-name | iconset --output <dir>>"
    )
}
