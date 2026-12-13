// Box2 stage screen: performer display protocol, version 1 (docs/design/PERFORMER_DISPLAY_PROTOCOL.md).
// The same rules as tools/programming/display_client.py, which CI runs against the real server.
//
// The screen shows only the picture it was sent, or black. It goes black when the view says not visible,
// when nothing has arrived for blank_after_s, when the stream ends or fails, when a picture cannot be
// fetched or decoded, and when the key is refused. It acknowledges a picture only after handing it to the
// display, and it never sends the key in a URL.

import Foundation
import UIKit

enum StageError: Error {
    case refused        // 403: the key was revoked or is wrong
    case incompatible   // the server speaks another protocol version
    case malformed
}

struct Hello: Decodable {
    let `protocol`: Int
    let endpoint: String
    let blank_after_s: Double?
}

struct ViewMessage: Decodable {  // not "View": that would hide SwiftUI.View in this module
    let v: Int
    let visible: Bool
    let src: String?
}

@MainActor
final class StageModel: ObservableObject {
    static let protocolVersion = 1
    private static let backoff: [Double] = [0.5, 1, 2, 4, 5]

    @Published private(set) var image: UIImage?
    @Published private(set) var connected = false

    private var server: URL?
    private var key = ""
    private var blankAfter: Double = 3
    private var lastEvent = Date.distantPast
    private var shown = -1
    private var loopTask: Task<Void, Never>?
    private var watchTask: Task<Void, Never>?

    private lazy var session: URLSession = {
        let c = URLSessionConfiguration.ephemeral
        c.requestCachePolicy = .reloadIgnoringLocalAndRemoteCacheData
        c.urlCache = nil
        c.httpCookieStorage = nil
        c.connectionProxyDictionary = [:]          // a stage screen never uses a proxy
        c.timeoutIntervalForRequest = 3            // also the idle timeout of the event stream
        c.waitsForConnectivity = false
        return URLSession(configuration: c)
    }()

    func start(server: URL, key: String) {
        stop()
        self.server = server
        self.key = key
        loopTask = Task { [weak self] in await self?.loop() }
        watchTask = Task { [weak self] in await self?.watch() }
    }

    func stop() {
        loopTask?.cancel()
        watchTask?.cancel()
        loopTask = nil
        watchTask = nil
        blank()
        connected = false
    }

    private func blank() {
        image = nil
    }

    private func request(_ path: String, body: Data? = nil) throws -> URLRequest {
        guard let server, let url = URL(string: path, relativeTo: server)?.absoluteURL,
              url.host == server.host, url.port == server.port else { throw StageError.malformed }
        var r = URLRequest(url: url)
        r.setValue(key, forHTTPHeaderField: "X-Display-Key")
        r.setValue("no-store", forHTTPHeaderField: "Cache-Control")
        if let body {
            r.httpMethod = "POST"
            r.httpBody = body
            r.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        return r
    }

    private func check(_ response: URLResponse) throws {
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        if code == 403 { throw StageError.refused }
        if code != 200 { throw StageError.malformed }
    }

    private func hello() async throws {
        let (data, response) = try await session.data(for: request("/hello"))
        try check(response)
        let h = try JSONDecoder().decode(Hello.self, from: data)
        guard h.protocol == Self.protocolVersion else { throw StageError.incompatible }
        blankAfter = h.blank_after_s ?? 3
    }

    // MARK: - loop

    private func loop() async {
        var attempt = 0
        while !Task.isCancelled {
            var streamed = false
            do {
                try await hello()
                shown = -1                          // a restarted server counts versions from 1 again
                let (bytes, response) = try await session.bytes(for: request("/events"))
                try check(response)
                streamed = true
                connected = true
                lastEvent = Date()
                var name = "message"
                var data = ""
                var line: [UInt8] = []
                // Read bytes, not .lines: an event ends at an empty line, which a line sequence may skip.
                for try await b in bytes {
                    if Task.isCancelled { break }
                    if b != 0x0A {
                        line.append(b)
                        if line.count > 65_536 { throw StageError.malformed }
                        continue
                    }
                    var text = String(decoding: line, as: UTF8.self)
                    if text.hasSuffix("\r") { text.removeLast() }
                    line.removeAll(keepingCapacity: true)
                    if text.isEmpty {
                        if !data.isEmpty { await dispatch(name, data) }
                        name = "message"
                        data = ""
                    } else if text.hasPrefix("event:") {
                        name = text.dropFirst(6).trimmingCharacters(in: .whitespaces)
                    } else if text.hasPrefix("data:") {
                        data += (data.isEmpty ? "" : "\n") + text.dropFirst(5).trimmingCharacters(in: .whitespaces)
                    }
                }
                blank()                             // the stream ended
            } catch StageError.refused {
                blank()
                attempt = Self.backoff.count - 1
            } catch StageError.incompatible {
                blank()
                attempt = Self.backoff.count - 1
            } catch {
                blank()
            }
            connected = false
            if streamed { attempt = 0 }
            let wait = Self.backoff[min(attempt, Self.backoff.count - 1)]
            attempt += 1
            try? await Task.sleep(nanoseconds: UInt64(wait * 1_000_000_000))
        }
    }

    private func watch() async {
        while !Task.isCancelled {
            try? await Task.sleep(nanoseconds: 500_000_000)
            if Date().timeIntervalSince(lastEvent) > blankAfter {
                blank()                             // quiet stream: never keep an old picture up
            }
        }
    }

    private func dispatch(_ name: String, _ data: String) async {
        lastEvent = Date()
        guard name == "view", let raw = data.data(using: .utf8),
              let view = try? JSONDecoder().decode(ViewMessage.self, from: raw) else { return }
        if view.v < shown { return }
        if !view.visible {
            blank()
            shown = view.v
            await ack(view.v)
            return
        }
        guard let src = view.src, src.hasPrefix("/p/"), src.hasSuffix(".jpg") else {
            blank()                                 // an unexpected address is never fetched or acknowledged
            return
        }
        do {
            let (body, response) = try await session.data(for: request(src))
            try check(response)
            guard let picture = UIImage(data: body), view.v >= shown else {
                blank()
                return
            }
            image = picture
            shown = view.v
            await nextFrame()
            await ack(view.v)
        } catch {
            blank()
        }
    }

    /// Two main-queue turns after setting the image: SwiftUI has handed the frame to the display by then.
    /// This is when the picture was committed, not when light left the screen; the physical measurement
    /// in the protocol document is what accepts a screen.
    private func nextFrame() async {
        await withCheckedContinuation { (c: CheckedContinuation<Void, Never>) in
            DispatchQueue.main.async { DispatchQueue.main.async { c.resume() } }
        }
    }

    private func ack(_ v: Int) async {
        guard let body = try? JSONSerialization.data(withJSONObject: ["v": v]),
              let r = try? request("/ack", body: body) else { return }
        _ = try? await session.data(for: r)
    }
}
