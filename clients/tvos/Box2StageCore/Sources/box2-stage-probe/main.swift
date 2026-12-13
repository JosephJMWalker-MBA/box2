// box2-stage-probe: the Apple TV app's protocol code (Box2StageCore) run against a real Box2 stage-screen
// server from a terminal, so its pairing and display rules are exercised end to end without Xcode.
//
//   box2-stage-probe pair SERVER KEY_OUT [KIND] [LABEL]   pair, print the code, save the key (mode 600)
//   box2-stage-probe watch SERVER KEY_FILE SECONDS        follow the stage feed, fetch and acknowledge pictures
//
// It prints one line per step. It is a test tool: it shows no picture, and it never prints the key.

import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import Box2StageCore

func say(_ line: String) {
    FileHandle.standardOutput.write(Data((line + "\n").utf8))
}

func fail(_ line: String, _ code: Int32) -> Never {
    FileHandle.standardError.write(Data((line + "\n").utf8))
    exit(code)
}

final class StreamDelegate: NSObject, URLSessionDataDelegate {
    let chunks: AsyncStream<Data>
    private let push: AsyncStream<Data>.Continuation
    var status = 0

    override init() {
        var c: AsyncStream<Data>.Continuation!
        chunks = AsyncStream { c = $0 }
        push = c
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
                    completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
        status = (response as? HTTPURLResponse)?.statusCode ?? 0
        completionHandler(status == 200 ? .allow : .cancel)
        if status != 200 { push.finish() }
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        push.yield(data)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        push.finish()
    }
}

func pair(_ args: [String]) async {
    guard args.count >= 2, let server = StageRules.serverAddress(args[0]) else {
        fail("usage: box2-stage-probe pair SERVER KEY_OUT [KIND] [LABEL]", 2)
    }
    let client = PairingClient(transport: URLSessionTransport(server: server),
                               kind: args.count > 2 ? args[2] : "tvos", label: args.count > 3 ? args[3] : "probe")
    let ticket: PairTicket
    do {
        ticket = try await client.begin()
    } catch PairError.closed(let m) {
        fail("closed: \(m)", 5)
    } catch {
        fail("refused: \(error)", 4)
    }
    say("code \(ticket.code)")
    let deadline = Date().addingTimeInterval(Double(min(ticket.expires_in, 120)))
    while Date() < deadline {
        try? await Task.sleep(nanoseconds: 300_000_000)
        switch try? await client.status(ticket) {
        case .approved(let key, let endpoint):
            let url = URL(fileURLWithPath: args[1])
            FileManager.default.createFile(atPath: url.path, contents: Data(key.utf8),
                                           attributes: [.posixPermissions: 0o600])
            say("paired \(endpoint)")
            return
        case .unknown:
            fail("unknown: the request expired, was refused or was already collected", 3)
        default:
            continue
        }
    }
    fail("timed out", 3)
}

func watch(_ args: [String]) async {
    guard args.count == 3, let server = StageRules.serverAddress(args[0]), let seconds = Double(args[2]),
          let key = try? String(contentsOfFile: args[1], encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines)
    else {
        fail("usage: box2-stage-probe watch SERVER KEY_FILE SECONDS", 2)
    }
    let transport = URLSessionTransport(server: server)
    let keyed = [StageProtocol.keyHeader: key]
    guard let (hs, hb) = try? await transport.send(HTTPExchange(method: "GET", path: "/hello", headers: keyed)) else {
        fail("no answer", 6)
    }
    if hs == 403 { say("refused"); exit(4) }
    guard hs == 200, let hello = try? StageRules.decode(hello: hb) else { fail("hello refused or incompatible", 4) }
    say("hello endpoint=\(hello.endpoint) blank_after=\(StageRules.blankAfter(hello))")

    let delegate = StreamDelegate()
    let session = URLSession(configuration: {
        let c = URLSessionConfiguration.ephemeral
        c.urlCache = nil
        c.connectionProxyDictionary = [:]
        c.timeoutIntervalForRequest = 3
        return c
    }(), delegate: delegate, delegateQueue: nil)
    let request = try! transport.request(HTTPExchange(method: "GET", path: "/events", headers: keyed))
    let task = session.dataTask(with: request)
    task.resume()
    let stop = Date().addingTimeInterval(seconds)
    Task { try? await Task.sleep(nanoseconds: UInt64(seconds * 1e9)); task.cancel() }

    var parser = EventParser()
    var shown = -1
    for await chunk in delegate.chunks {
        let events: [ServerEvent]
        do { events = try parser.feed(chunk) } catch { say("blank malformed"); break }
        for e in events {
            if e.name == "beat" { continue }
            guard let view = EventParser.view(e) else { continue }
            switch StageRules.decide(view, shown: shown) {
            case .ignore:
                say("{\"v\":\(view.v),\"action\":\"ignored\"}")
            case .blankNoAck:
                say("{\"v\":\(view.v),\"action\":\"blank-refused-address\"}")
            case .blankAndAck(let v):
                shown = v
                _ = try? await transport.send(HTTPExchange(method: "POST", path: "/ack",
                    headers: keyed.merging(["Content-Type": "application/json"]) { a, _ in a },
                    body: Data("{\"v\":\(v)}".utf8)))
                say("{\"v\":\(v),\"action\":\"blank\"}")
            case .fetch(let path, let v):
                guard let (ps, body) = try? await transport.send(HTTPExchange(method: "GET", path: path, headers: keyed)),
                      ps == 200, body.starts(with: [0xFF, 0xD8]) else {
                    say("{\"v\":\(v),\"action\":\"blank-fetch-failed\"}")
                    continue
                }
                shown = v
                _ = try? await transport.send(HTTPExchange(method: "POST", path: "/ack",
                    headers: keyed.merging(["Content-Type": "application/json"]) { a, _ in a },
                    body: Data("{\"v\":\(v)}".utf8)))
                say("{\"v\":\(v),\"action\":\"shown\",\"bytes\":\(body.count)}")
            }
        }
    }
    if delegate.status == 403 { say("refused"); exit(4) }
    say(Date() < stop ? "stream ended" : "done")
}

let argv = Array(CommandLine.arguments.dropFirst())
switch argv.first {
case "pair": await pair(Array(argv.dropFirst()))
case "watch": await watch(Array(argv.dropFirst()))
default: fail("usage: box2-stage-probe pair|watch ...", 2)
}
