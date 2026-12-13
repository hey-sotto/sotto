// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation
@testable import SottoWorkspace
import XCTest

final class SearxngProbeTests: XCTestCase {
    private let base = URL(string: "http://127.0.0.1:8888")!

    override func setUp() {
        super.setUp()
        SearxngStubProtocol.reset()
    }

    override func tearDown() {
        SearxngStubProtocol.reset()
        super.tearDown()
    }

    private func probe(timeout: TimeInterval = 3) -> NativeSearxngProbe {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [SearxngStubProtocol.self]
        return NativeSearxngProbe(
            baseURL: base,
            session: URLSession(configuration: configuration),
            timeout: timeout
        )
    }

    private func respond(_ status: Int, _ body: String) {
        SearxngStubProtocol.responder = { _ in .reply(status, Data(body.utf8)) }
    }

    func testAResultsArrayMeansSearxngIsWorking() async {
        respond(200, #"{"results":[{"title":"x"}]}"#)
        let found = await probe().detect()
        XCTAssertEqual(found, base)
    }

    func testAnEmptyResultsArrayStillCounts() async {
        respond(200, #"{"results":[]}"#)
        let found = await probe().detect()
        XCTAssertEqual(found, base)
    }

    func testJSONWithoutResultsIsNotSearxng() async {
        respond(200, #"{"query":"x"}"#)
        let found = await probe().detect()
        XCTAssertNil(found)
    }

    func testResultsThatIsNotAnArrayIsNotSearxng() async {
        respond(200, #"{"results":"nope"}"#)
        let found = await probe().detect()
        XCTAssertNil(found)
    }

    func testAnHTMLBodyIsNotSearxng() async {
        respond(200, "<html><body>hello</body></html>")
        let found = await probe().detect()
        XCTAssertNil(found)
    }

    func testForbiddenWhenJSONFormatIsDisabled() async {
        respond(403, #"{"results":[]}"#)
        let found = await probe().detect()
        XCTAssertNil(found)
    }

    func testAServerErrorIsNil() async {
        respond(500, #"{"results":[]}"#)
        let found = await probe().detect()
        XCTAssertNil(found)
    }

    func testAnEmptyBodyIsNil() async {
        respond(200, "")
        let found = await probe().detect()
        XCTAssertNil(found)
    }

    func testAConnectionFailureIsNil() async {
        SearxngStubProtocol.responder = { _ in .fail(URLError(.cannotConnectToHost)) }
        let found = await probe().detect()
        XCTAssertNil(found)
    }

    func testASlowResponseIsNilAfterTheTimeout() async {
        SearxngStubProtocol.responder = { _ in .delayed(2, 200, Data(#"{"results":[]}"#.utf8)) }
        let started = Date()
        let found = await probe(timeout: 0.2).detect()
        XCTAssertNil(found)
        XCTAssertLessThan(Date().timeIntervalSince(started), 1.5)
    }

    func testTheRequestIsAGetForTheJSONSearch() async {
        respond(200, #"{"results":[]}"#)
        _ = await probe().detect()
        let request = SearxngStubProtocol.lastRequest
        XCTAssertEqual(request?.httpMethod, "GET")
        XCTAssertEqual(request?.url?.absoluteString, "http://127.0.0.1:8888/search?q=sotto&format=json")
    }
}

private enum SearxngStubReply {
    case reply(Int, Data)
    case fail(URLError)
    case delayed(TimeInterval, Int, Data)
}

/// Answers every request from a closure so no test touches a real port.
private final class SearxngStubProtocol: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var responder: (@Sendable (URLRequest) -> SearxngStubReply)?
    nonisolated(unsafe) static var lastRequest: URLRequest?

    static func reset() {
        responder = nil
        lastRequest = nil
    }

    override static func canInit(with _: URLRequest) -> Bool {
        true
    }

    override static func canonicalRequest(for request: URLRequest) -> URLRequest {
        request
    }

    override func startLoading() {
        Self.lastRequest = request
        guard let reply = Self.responder?(request) else {
            client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse))
            return
        }
        switch reply {
        case let .reply(status, data):
            deliver(status, data)
        case let .fail(error):
            client?.urlProtocol(self, didFailWithError: error)
        case let .delayed(seconds, status, data):
            DispatchQueue.global().asyncAfter(deadline: .now() + seconds) { [self] in
                deliver(status, data)
            }
        }
    }

    private func deliver(_ status: Int, _ data: Data) {
        guard let url = request.url,
              let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: nil)
        else { return }
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
