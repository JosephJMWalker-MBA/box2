// Box2 stage screen: performer display protocol, version 1 (docs/design/PERFORMER_DISPLAY_PROTOCOL.md).
// The protocol rules (event parsing, which pictures to fetch, reconnection delays, addresses) live in
// Box2StageCore, which is compiled and tested on Linux and run against the real server in CI. This file only
// connects them to the screen.
//
// The screen shows only the picture it was sent, or black. It goes black when the view says not visible,
// when nothing has arrived for blank_after_s, when the stream ends or fails, when a picture cannot be
// fetched or decoded, and when the key is refused. It acknowledges a picture only after handing it to the
// display, and it never sends the key in a URL.

import Box2StageCore
import Combine               // ObservableObject and @Published
import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking  // only where Foundation is split (the Linux type-check)
#endif
import UIKit

@MainActor
final class StageModel: ObservableObject {
    @Published private(set) var image: UIImage?
    @Published private(set) var connected = false
    @Published private(set) var refused = false

    private var server: URL?
    private var key = ""
    private var blankAfter = StageProtocol.defaultBlankAfter
    private var lastEvent = Date.distantPast
    private var shown = -1
    private var loopTask: Task<Void, Never>?
    private var watchTask: Task<Void, Never>?
    private let session = StageSession.make()

    func start(server: URL, key: String) {
        stop()
        self.server = server
        self.key = key
        refused = false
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
        guard let server, let url = StageRules.url(path, on: server) else { throw StageError.malformed }
        var r = URLRequest(url: url)
        r.setValue(key, forHTTPHeaderField: StageProtocol.keyHeader)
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
        blankAfter = StageRules.blankAfter(try StageRules.decode(hello: data))
    }

    // MARK: - loop

    private func loop() async {
        var backoff = Backoff()
        while !Task.isCancelled {
            do {
                try await hello()
                shown = -1                          // a restarted server counts versions from 1 again
                let (bytes, response) = try await session.bytes(for: request("/events"))
                try check(response)
                backoff.reset()
                refused = false
                connected = true
                lastEvent = Date()
                var parser = EventParser()
                // Bytes, not .lines: an event ends at an empty line, which a line sequence may skip.
                for try await b in bytes {
                    if Task.isCancelled { break }
                    if let event = try parser.feed(byte: b) { await dispatch(event) }
                }
                blank()                             // the stream ended
            } catch StageError.refused {
                blank()
                refused = true
                backoff.longest()
            } catch StageError.incompatible {
                blank()
                backoff.longest()
            } catch {
                blank()
            }
            connected = false
            try? await Task.sleep(nanoseconds: UInt64(backoff.next() * 1_000_000_000))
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

    private func dispatch(_ event: ServerEvent) async {
        lastEvent = Date()
        guard let view = EventParser.view(event) else { return }
        switch StageRules.decide(view, shown: shown) {
        case .ignore:
            return                                  // older than the picture on screen
        case .blankNoAck:
            blank()                                 // an unexpected address is never fetched or acknowledged
        case .blankAndAck(let v):
            blank()
            shown = v
            await ack(v)
        case .fetch(let path, let v):
            do {
                let (body, response) = try await session.data(for: request(path))
                try check(response)
                guard let picture = UIImage(data: body), v >= shown else {
                    blank()
                    return
                }
                image = picture
                shown = v
                await nextFrame()
                await ack(v)
            } catch {
                blank()
            }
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
