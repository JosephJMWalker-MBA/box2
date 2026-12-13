// HTTPTransport over URLSession, set up the way a stage screen must be: no proxy, no cache, no cookies,
// short timeouts, and never a request to another server.

import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

public enum StageSession {
    public static func make(timeout: TimeInterval = 3) -> URLSession {
        let c = URLSessionConfiguration.ephemeral
        c.requestCachePolicy = .reloadIgnoringLocalAndRemoteCacheData
        c.urlCache = nil
        c.httpCookieStorage = nil
        c.connectionProxyDictionary = [:]          // a stage screen never uses a proxy
        c.timeoutIntervalForRequest = timeout      // also the idle timeout of the event stream
        #if !canImport(FoundationNetworking)
        c.waitsForConnectivity = false
        #endif
        return URLSession(configuration: c)
    }
}

public final class URLSessionTransport: HTTPTransport {
    public let server: URL
    private let session: URLSession

    public init(server: URL, session: URLSession = StageSession.make()) {
        self.server = server
        self.session = session
    }

    public func request(_ exchange: HTTPExchange) throws -> URLRequest {
        guard let url = StageRules.url(exchange.path, on: server) else { throw StageError.malformed }
        var r = URLRequest(url: url)
        r.httpMethod = exchange.method
        r.httpBody = exchange.body
        r.setValue("no-store", forHTTPHeaderField: "Cache-Control")
        for (k, v) in exchange.headers { r.setValue(v, forHTTPHeaderField: k) }
        return r
    }

    public func send(_ exchange: HTTPExchange) async throws -> (status: Int, body: Data) {
        let r = try request(exchange)
        let (data, response): (Data, URLResponse) = try await withCheckedThrowingContinuation { c in
            session.dataTask(with: r) { data, response, error in
                if let error { c.resume(throwing: error); return }
                guard let response else { c.resume(throwing: StageError.malformed); return }
                c.resume(returning: (data ?? Data(), response))
            }.resume()
        }
        return ((response as? HTTPURLResponse)?.statusCode ?? 0, data)
    }
}
