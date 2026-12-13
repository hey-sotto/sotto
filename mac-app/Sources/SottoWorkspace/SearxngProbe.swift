// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// Finds a working local SearXNG instance for web search setup.
public protocol SearxngProbing: Sendable {
    /// Returns the base URL of a working SearXNG, or nil when none answers.
    func detect() async -> URL?
}

/// The real probe: one JSON search against a SearXNG on this Mac.
///
/// The probe sends a real query, which SearXNG forwards to its upstream engines, so
/// callers must only run it while the saved SearXNG URL is empty. A working instance
/// answers HTTP 200 with a JSON object whose `results` key is an array (an empty array
/// counts, since a real SearXNG with no hits still works). Anything else is nil:
/// refused connection, timeout, a non-200 status such as 403 when the JSON format is
/// disabled, an HTML or empty body, or JSON without a `results` array. It never throws
/// and never logs the query or the body. A redirect is treated as no SearXNG.
public struct NativeSearxngProbe: SearxngProbing {
    private let baseURL: URL
    private let session: URLSession
    private let timeout: TimeInterval

    /// Creates a probe.
    ///
    /// - Parameters:
    ///   - baseURL: Where SearXNG would listen. Defaults to the local appliance port.
    ///   - session: The URL session used for the search.
    ///   - timeout: Seconds to wait before giving up.
    public init(
        baseURL: URL = URL(string: "http://127.0.0.1:8888")!,
        session: URLSession = .shared,
        timeout: TimeInterval = 3
    ) {
        self.baseURL = baseURL
        self.session = session
        self.timeout = timeout
    }

    /// Runs one JSON search and returns the base URL only if SearXNG answered properly.
    public func detect() async -> URL? {
        guard var components = URLComponents(url: baseURL, resolvingAgainstBaseURL: false) else {
            return nil
        }
        components.path = "/search"
        components.queryItems = [
            URLQueryItem(name: "q", value: "sotto"),
            URLQueryItem(name: "format", value: "json"),
        ]
        guard let url = components.url else { return nil }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: timeout)
        request.httpMethod = "GET"
        do {
            let (data, response) = try await session.data(for: request, delegate: RedirectRefusingDelegate())
            guard !Task.isCancelled,
                  (response as? HTTPURLResponse)?.statusCode == 200,
                  let object = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  object["results"] is [Any]
            else { return nil }
            return baseURL
        } catch {
            return nil
        }
    }
}

/// Refuses every redirect, so the 3xx answer reaches the status check and fails it.
private final class RedirectRefusingDelegate: NSObject, URLSessionTaskDelegate, Sendable {
    func urlSession(
        _: URLSession,
        task _: URLSessionTask,
        willPerformHTTPRedirection _: HTTPURLResponse,
        newRequest _: URLRequest,
        completionHandler: @escaping @Sendable (URLRequest?) -> Void
    ) {
        completionHandler(nil)
    }
}
