// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import CryptoKit
import Foundation
@testable import Updater
import XCTest

final class UpdateSignatureTests: XCTestCase {
    private let payload = Data("a release disk image".utf8)

    func testAcceptsASignatureFromTheMatchingKey() throws {
        let key = Curve25519.Signing.PrivateKey()
        let signature = try key.signature(for: payload).base64EncodedString()
        XCTAssertTrue(
            UpdateSignature.isValid(
                signature,
                for: payload,
                publicKey: key.publicKey.rawRepresentation.base64EncodedString()
            )
        )
    }

    func testRejectsTamperedBytes() throws {
        let key = Curve25519.Signing.PrivateKey()
        let signature = try key.signature(for: payload).base64EncodedString()
        XCTAssertFalse(
            UpdateSignature.isValid(
                signature,
                for: payload + Data([0x00]),
                publicKey: key.publicKey.rawRepresentation.base64EncodedString()
            )
        )
    }

    func testRejectsAnotherKeysSignature() throws {
        let signer = Curve25519.Signing.PrivateKey()
        let other = Curve25519.Signing.PrivateKey()
        let signature = try signer.signature(for: payload).base64EncodedString()
        XCTAssertFalse(
            UpdateSignature.isValid(
                signature,
                for: payload,
                publicKey: other.publicKey.rawRepresentation.base64EncodedString()
            )
        )
    }

    func testRejectsGarbageInsteadOfThrowing() {
        let key = Curve25519.Signing.PrivateKey().publicKey.rawRepresentation.base64EncodedString()
        XCTAssertFalse(UpdateSignature.isValid("not base64 !!", for: payload, publicKey: key))
        XCTAssertFalse(UpdateSignature.isValid("", for: payload, publicKey: key))
        XCTAssertFalse(UpdateSignature.isValid("c2ln", for: payload, publicKey: "not base64 !!"))
        // A 31-byte key is not a Curve25519 key; CryptoKit would throw on it.
        let short = Data(repeating: 7, count: 31).base64EncodedString()
        XCTAssertFalse(UpdateSignature.isValid("c2ln", for: payload, publicKey: short))
    }
}

final class UpdaterConfigurationTests: XCTestCase {
    private let key = Data(repeating: 3, count: 32).base64EncodedString()

    func testReadsTheFeedAndKeyFromTheBundle() throws {
        let configuration = try XCTUnwrap(UpdaterConfiguration(infoDictionary: [
            "SOTTOUpdateFeedURL": "https://updates.example.invalid/appcast.xml",
            "SOTTOUpdatePublicEDKey": key,
        ]))
        XCTAssertEqual(configuration.feedURL.absoluteString, "https://updates.example.invalid/appcast.xml")
        XCTAssertEqual(configuration.publicKey, key)
    }

    func testAnUnconfiguredBuildHasNoUpdater() {
        // A build with no feed is the normal local `make package` case: the surface says
        // "not configured" rather than silently checking somebody else's feed.
        XCTAssertNil(UpdaterConfiguration(infoDictionary: [:]))
        XCTAssertNil(UpdaterConfiguration(infoDictionary: ["SOTTOUpdatePublicEDKey": key]))
        XCTAssertNil(UpdaterConfiguration(infoDictionary: [
            "SOTTOUpdateFeedURL": "https://updates.example.invalid/appcast.xml",
        ]))
        XCTAssertNil(UpdaterConfiguration(infoDictionary: [
            "SOTTOUpdateFeedURL": "  ",
            "SOTTOUpdatePublicEDKey": key,
        ]))
    }

    func testRefusesAPlaintextFeedOrAKeyThatIsNotAKey() {
        XCTAssertNil(UpdaterConfiguration(infoDictionary: [
            "SOTTOUpdateFeedURL": "http://updates.example.invalid/appcast.xml",
            "SOTTOUpdatePublicEDKey": key,
        ]))
        XCTAssertNil(UpdaterConfiguration(infoDictionary: [
            "SOTTOUpdateFeedURL": "https://updates.example.invalid/appcast.xml",
            "SOTTOUpdatePublicEDKey": Data(repeating: 3, count: 16).base64EncodedString(),
        ]))
        XCTAssertNil(UpdaterConfiguration(infoDictionary: [
            "SOTTOUpdateFeedURL": "https://updates.example.invalid/appcast.xml",
            "SOTTOUpdatePublicEDKey": "not base64 !!",
        ]))
    }
}

final class UpdateSigningTests: XCTestCase {
    func testAGeneratedKeyPairSignsWhatItVerifies() throws {
        let payload = Data("a release disk image".utf8)
        let pair = UpdateSigning.generateKeyPair()

        let signature = try UpdateSigning.sign(payload, privateKey: pair.privateKey)

        XCTAssertTrue(UpdateSignature.isValid(signature, for: payload, publicKey: pair.publicKey))
        XCTAssertFalse(
            UpdateSignature.isValid(signature, for: payload + Data([0x01]), publicKey: pair.publicKey)
        )
    }

    func testTwoKeyPairsAreNotTheSame() {
        XCTAssertNotEqual(
            UpdateSigning.generateKeyPair().privateKey,
            UpdateSigning.generateKeyPair().privateKey
        )
    }

    func testRefusesAPrivateKeyThatIsNotOne() {
        XCTAssertThrowsError(try UpdateSigning.sign(Data(), privateKey: "not base64 !!")) { error in
            XCTAssertEqual(error as? SigningError, .invalidPrivateKey)
        }
        XCTAssertThrowsError(
            try UpdateSigning.sign(Data(), privateKey: Data(repeating: 1, count: 8).base64EncodedString())
        )
    }

    func testSigningReportsTheKeyItActuallySignedWith() throws {
        // Any 32 bytes are a valid Ed25519 private key, so pasting the public half signs
        // happily and produces a signature every client rejects. The signer cannot detect
        // that, so it reports the public key its input derives to and the maintainer
        // compares it with the one in the build.
        let pair = UpdateSigning.generateKeyPair()
        XCTAssertEqual(try UpdateSigning.publicKey(forPrivateKey: pair.privateKey), pair.publicKey)

        let wrongHalf = try UpdateSigning.publicKey(forPrivateKey: pair.publicKey)
        XCTAssertNotEqual(wrongHalf, pair.publicKey, "signing with the public half is visibly wrong")

        let payload = Data("a release disk image".utf8)
        let signature = try UpdateSigning.sign(payload, privateKey: pair.publicKey)
        XCTAssertFalse(
            UpdateSignature.isValid(signature, for: payload, publicKey: pair.publicKey),
            "and it does not verify, which is why the report matters"
        )
    }

    func testDerivingRefusesAPrivateKeyThatIsNotOne() {
        XCTAssertThrowsError(try UpdateSigning.publicKey(forPrivateKey: "not base64 !!")) { error in
            XCTAssertEqual(error as? SigningError, .invalidPrivateKey)
        }
    }
}
