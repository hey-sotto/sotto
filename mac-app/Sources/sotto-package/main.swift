// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Foundation
import Packaging
import Updater

// sotto-package renders the app-bundle metadata for scripts/package.sh, so the bundle
// identity stays single-sourced in the Packaging library rather than being duplicated
// in shell. It is a build-time helper, not a shipped service.
//
// Usage:
//   sotto-package info-plist --version <x.y.z> [--update-feed <url> --update-key <b64>]
//                                                 prints Info.plist to stdout
//   sotto-package app-name                        prints the .app directory name
//   sotto-package executable-name                 prints the Contents/MacOS/ binary name
//   sotto-package appcast --version <x.y.z> --url <url> --length <bytes>
//                 --signature <b64> [--min-system <x.y>] [--notes-url <url>]
//                 [--summary <text>]                prints the release feed to stdout
//   sotto-package keygen                          prints a new signing key pair
//   sotto-package sign --key <file> --file <dmg>  prints the release's base64 signature
//   sotto-package verify --public-key <b64> --signature <b64> --file <dmg>"
//                                                 exits 0 when the signature verifies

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
    // Both or neither: a feed with no key would be an app that trusts whatever it is
    // handed, which the app itself also refuses (UpdaterConfiguration returns nil).
    let feed = value(of: "--update-feed", in: arguments)
    let key = value(of: "--update-key", in: arguments)
    if (feed == nil) != (key == nil) {
        fail("--update-feed and --update-key must be given together")
    }
    print(
        BundleManifest.sotto(version: version, updateFeedURL: feed, updatePublicKey: key).infoPlist(),
        terminator: ""
    )
case "app-name":
    print(SottoIdentity.appBundleName)
case "executable-name":
    print(SottoIdentity.executableName)
case "appcast":
    guard let versionText = value(of: "--version", in: arguments),
          let version = AppVersion(versionText)
    else {
        fail("--version is required and must be a version")
    }
    guard let urlText = value(of: "--url", in: arguments), let url = URL(string: urlText),
          url.scheme?.lowercased() == "https", url.host?.isEmpty == false
    else {
        // The app drops a non-HTTPS enclosure, so publishing one would look like a
        // release that exists and is never offered.
        fail("--url is required and must be an https URL")
    }
    guard let lengthText = value(of: "--length", in: arguments), let length = Int64(lengthText),
          length > 0
    else {
        fail("--length is required and must be a positive byte count")
    }
    guard let signature = value(of: "--signature", in: arguments), !signature.isEmpty else {
        fail("--signature is required (base64 Ed25519 over the .dmg)")
    }
    guard length <= AppcastItem.maximumLength else {
        fail("--length is larger than the \(AppcastItem.maximumLength) byte ceiling the app accepts")
    }
    // A flag that is given but unusable fails here rather than silently dropping out of
    // the feed: a missing floor would offer the release to Macs that cannot run it.
    let minimumSystemText = value(of: "--min-system", in: arguments) ?? SottoIdentity.minimumSystemVersion
    guard let minimumSystem = AppVersion(minimumSystemText) else {
        fail("--min-system must be a version, for example 14.0")
    }
    var notesURL: URL?
    if let notesText = value(of: "--notes-url", in: arguments) {
        guard let parsed = URL(string: notesText), parsed.scheme?.lowercased() == "https",
              parsed.host?.isEmpty == false
        else {
            fail("--notes-url must be an https URL")
        }
        notesURL = parsed
    }
    let item = AppcastItem(
        version: version,
        title: "Sotto \(version)",
        enclosureURL: url,
        length: length,
        signature: signature,
        minimumSystemVersion: minimumSystem,
        releaseNotesURL: notesURL,
        summary: value(of: "--summary", in: arguments)
    )
    print(Appcast(title: SottoIdentity.displayName, items: [item]).rss(), terminator: "")
case "keygen":
    // The private half is a real secret: it never goes near this repository, CI, or a
    // build machine. It signs releases on the maintainer's own machine and nothing else.
    let pair = UpdateSigning.generateKeyPair()
    FileHandle.standardError.write(Data(
        "sotto-package: keep the private key offline; only the public key ships in a bundle\n".utf8
    ))
    print("private: \(pair.privateKey)")
    print("public: \(pair.publicKey)")
case "sign":
    guard let keyPath = value(of: "--key", in: arguments), !keyPath.isEmpty else {
        fail("--key is required (a file holding the base64 private key)")
    }
    guard let filePath = value(of: "--file", in: arguments), !filePath.isEmpty else {
        fail("--file is required (the .dmg to sign)")
    }
    do {
        let key = try String(contentsOfFile: keyPath, encoding: .utf8)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let payload = try Data(contentsOf: URL(fileURLWithPath: filePath))
        try print(UpdateSigning.sign(payload, privateKey: key))
    } catch {
        fail("could not sign \(filePath): \(error)")
    }
case "verify":
    guard let publicKey = value(of: "--public-key", in: arguments), !publicKey.isEmpty,
          let signature = value(of: "--signature", in: arguments), !signature.isEmpty,
          let filePath = value(of: "--file", in: arguments), !filePath.isEmpty
    else {
        fail("verify needs --public-key, --signature and --file")
    }
    guard let payload = try? Data(contentsOf: URL(fileURLWithPath: filePath)) else {
        fail("could not read \(filePath)")
    }
    guard UpdateSignature.isValid(signature, for: payload, publicKey: publicKey) else {
        fail("the signature does not match the public key")
    }
default:
    fail(
        "usage: sotto-package <info-plist --version <x.y.z> [--update-feed <url> --update-key <b64>]"
            + " | app-name | executable-name"
            + " | appcast --version <x.y.z> --url <url> --length <bytes> --signature <b64>"
            + " [--min-system <x.y>] [--notes-url <url>] [--summary <text>]"
            + " | keygen | sign --key <file> --file <dmg>"
            + " | verify --public-key <b64> --signature <b64> --file <dmg>>"
    )
}
