// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import CryptoKit
import Foundation
@testable import Updater
import XCTest

/// A transport with a scripted feed and a scripted download.
private final class FakeTransport: UpdateTransport, @unchecked Sendable {
    var feed: Result<Data, Error> = .success(Data())
    var payload: Result<Data, Error> = .success(Data())
    private(set) var fetched: [URL] = []
    private(set) var downloaded: [URL] = []

    func data(from url: URL) async throws -> Data {
        fetched.append(url)
        return try feed.get()
    }

    func download(
        from url: URL,
        expectedLength _: Int64,
        progress: @escaping @Sendable (Double) -> Void
    ) async throws -> Data {
        downloaded.append(url)
        progress(1)
        return try payload.get()
    }
}

/// An installer that records what it was handed.
private final class FakeInstaller: UpdateInstaller, @unchecked Sendable {
    private(set) var installed: [URL] = []

    func install(_ diskImage: URL) async throws {
        installed.append(diskImage)
    }
}

final class SottoUpdateServiceTests: XCTestCase {
    private let signingKey = Curve25519.Signing.PrivateKey()
    private let payload = Data("a signed disk image".utf8)
    private var staging = FileManager.default.temporaryDirectory

    override func setUpWithError() throws {
        staging = FileManager.default.temporaryDirectory
            .appendingPathComponent("sotto-update-tests-\(UUID().uuidString)")
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: staging)
    }

    private var publicKey: String {
        signingKey.publicKey.rawRepresentation.base64EncodedString()
    }

    private func signature() throws -> String {
        try signingKey.signature(for: payload).base64EncodedString()
    }

    private func feed(version: String, signature: String, length: Int64) -> Data {
        let item = AppcastItem(
            version: AppVersion(version)!,
            title: "Version \(version)",
            enclosureURL: URL(string: "https://updates.example.invalid/Sotto-\(version).dmg")!,
            length: length,
            signature: signature,
            minimumSystemVersion: AppVersion("14.0"),
            releaseNotesURL: nil,
            summary: nil
        )
        return Data(Appcast(title: "Sotto", items: [item]).rss().utf8)
    }

    private func makeService(
        transport: FakeTransport,
        installer: FakeInstaller = FakeInstaller(),
        currentVersion: String = "0.14.0"
    ) -> SottoUpdateService {
        SottoUpdateService(
            configuration: UpdaterConfiguration(
                feedURL: URL(string: "https://updates.example.invalid/appcast.xml")!,
                publicKey: publicKey
            ),
            currentVersion: AppVersion(currentVersion)!,
            systemVersion: AppVersion("15.0")!,
            transport: transport,
            installer: installer,
            stagingDirectory: staging
        )
    }

    func testChecksTheConfiguredFeedAndOffersTheNewerRelease() async throws {
        let transport = FakeTransport()
        transport.feed = try .success(feed(version: "0.15.0", signature: signature(), length: Int64(payload.count)))

        let candidate = try await makeService(transport: transport).check(skipping: nil)

        XCTAssertEqual(candidate?.version, AppVersion("0.15.0"))
        XCTAssertEqual(transport.fetched.map(\.absoluteString), ["https://updates.example.invalid/appcast.xml"])
    }

    func testAnUpToDateAppIsOfferedNothing() async throws {
        let transport = FakeTransport()
        transport.feed = try .success(feed(version: "0.14.0", signature: signature(), length: Int64(payload.count)))
        let candidate = try await makeService(transport: transport).check(skipping: nil)
        XCTAssertNil(candidate)
    }

    func testDownloadWritesTheImageOnlyWhenItsSignatureVerifies() async throws {
        let transport = FakeTransport()
        transport.payload = .success(payload)
        let item = try await usableItem(signature: signature(), length: Int64(payload.count))

        let file = try await makeService(transport: transport).download(item) { _ in }

        XCTAssertEqual(try Data(contentsOf: file), payload)
        XCTAssertEqual(file.lastPathComponent, "Sotto-0.15.0.dmg")
        XCTAssertEqual(transport.downloaded.map(\.lastPathComponent), ["Sotto-0.15.0.dmg"])
    }

    func testDownloadRefusesBytesTheKeyDidNotSign() async throws {
        // The whole point of the mechanism: a feed (or anyone who can answer for the
        // download host) cannot hand this app a binary the maintainer did not sign.
        let transport = FakeTransport()
        // Same length as the signed payload, so this is the signature check failing and
        // not the cheap size check in front of it.
        transport.payload = .success(Data("x signed disk image".utf8))
        let item = try await usableItem(signature: signature(), length: Int64(payload.count))

        await assertThrows(UpdateError.signatureMismatch) {
            _ = try await self.makeService(transport: transport).download(item) { _ in }
        }
        XCTAssertFalse(
            FileManager.default.fileExists(atPath: staging.appendingPathComponent("Sotto-0.15.0.dmg").path),
            "an unverified image is never left on disk"
        )
    }

    func testDownloadRefusesAnImageOfTheWrongSize() async throws {
        let transport = FakeTransport()
        transport.payload = .success(payload)
        let item = try await usableItem(signature: signature(), length: 999_999)

        await assertThrows(UpdateError.lengthMismatch) {
            _ = try await self.makeService(transport: transport).download(item) { _ in }
        }
    }

    func testInstallHandsTheVerifiedImageToTheInstaller() async throws {
        let transport = FakeTransport()
        transport.payload = .success(payload)
        let installer = FakeInstaller()
        let service = makeService(transport: transport, installer: installer)
        let item = try await usableItem(signature: signature(), length: Int64(payload.count))

        let file = try await service.download(item) { _ in }
        try await service.install(file)

        XCTAssertEqual(installer.installed, [file])
    }

    func testAFeedThatFailsToFetchSurfacesItsError() async {
        let transport = FakeTransport()
        transport.feed = .failure(URLError(.notConnectedToInternet))
        do {
            _ = try await makeService(transport: transport).check(skipping: nil)
            XCTFail("expected the transport error")
        } catch {
            XCTAssertEqual((error as? URLError)?.code, .notConnectedToInternet)
        }
    }

    /// The 0.15.0 item from a scripted feed, via the real check path.
    private func usableItem(signature: String, length: Int64) async throws -> AppcastItem {
        let transport = FakeTransport()
        transport.feed = .success(feed(version: "0.15.0", signature: signature, length: length))
        let candidate = try await makeService(transport: transport).check(skipping: nil)
        return try XCTUnwrap(candidate)
    }

    /// Asserts an async call throws a specific `UpdateError`.
    private func assertThrows(
        _ expected: UpdateError,
        file: StaticString = #filePath,
        line: UInt = #line,
        _ body: @escaping () async throws -> Void
    ) async {
        do {
            try await body()
            XCTFail("expected \(expected)", file: file, line: line)
        } catch let error as UpdateError {
            XCTAssertEqual(error, expected, file: file, line: line)
        } catch {
            XCTFail("expected \(expected), got \(error)", file: file, line: line)
        }
    }
}

final class UpdaterPreferencesTests: XCTestCase {
    private var defaults: UserDefaults!
    private let suite = "sotto.updater.tests.\(UUID().uuidString)"

    override func setUpWithError() throws {
        defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
    }

    override func tearDownWithError() throws {
        defaults.removePersistentDomain(forName: suite)
    }

    func testAutomaticChecksAreOnUntilTheUserTurnsThemOff() {
        // The appliance is single-user and self-hosted; a stale build with a fixed
        // security bug is the worse default. The check is still one HTTPS GET of a
        // static file, and the surface says so.
        let preferences = UserDefaultsUpdaterPreferences(defaults: defaults)
        XCTAssertTrue(preferences.checksAutomatically)

        preferences.checksAutomatically = false
        XCTAssertFalse(UserDefaultsUpdaterPreferences(defaults: defaults).checksAutomatically)
    }

    func testRemembersTheSkippedVersionAndTheLastCheck() {
        let preferences = UserDefaultsUpdaterPreferences(defaults: defaults)
        XCTAssertNil(preferences.skippedVersion)
        XCTAssertNil(preferences.lastCheck)

        preferences.skippedVersion = AppVersion("1.2.3")
        preferences.lastCheck = Date(timeIntervalSince1970: 1_700_000_000)

        let reread = UserDefaultsUpdaterPreferences(defaults: defaults)
        XCTAssertEqual(reread.skippedVersion, AppVersion("1.2.3"))
        XCTAssertEqual(reread.lastCheck, Date(timeIntervalSince1970: 1_700_000_000))
    }

    func testIgnoresAStoredVersionThatIsNotOne() {
        defaults.set("garbage", forKey: "updater.skippedVersion")
        XCTAssertNil(UserDefaultsUpdaterPreferences(defaults: defaults).skippedVersion)
    }
}
