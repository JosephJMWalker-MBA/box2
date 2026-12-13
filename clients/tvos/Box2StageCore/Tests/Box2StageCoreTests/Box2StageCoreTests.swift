import Foundation
import XCTest
@testable import Box2StageCore

final class EventParserTests: XCTestCase {
    func testEventsEndAtAnEmptyLineInAnySplit() throws {
        let raw = Array("event: view\ndata: {\"v\":3,\"visible\":true,\"src\":\"/p/abc.jpg\"}\n\nevent: beat\r\ndata: {\"t\":1}\r\n\r\n".utf8)
        for cut in 0...raw.count {                       // the network may split anywhere
            var p = EventParser()
            let events = try p.feed(raw[..<cut]) + p.feed(raw[cut...])
            XCTAssertEqual(events.map(\.name), ["view", "beat"], "split at \(cut)")
            XCTAssertEqual(EventParser.view(events[0]), ViewMessage(v: 3, visible: true, src: "/p/abc.jpg"))
        }
    }

    func testCommentsMultiLineDataAndNoEventWithoutData() throws {
        var p = EventParser()
        let e = try p.feed(Array(": keep-alive\n\nevent: view\ndata: a\ndata: b\n\nevent: x\n\n".utf8))
        XCTAssertEqual(e, [ServerEvent(name: "view", data: "a\nb")])
        XCTAssertNil(EventParser.view(e[0]))             // not JSON: no view, the screen does nothing
    }

    func testAnOverLongLineIsRefused() {
        var p = EventParser()
        XCTAssertThrowsError(try p.feed([UInt8](repeating: 0x61, count: StageProtocol.maxLine + 1))) {
            XCTAssertEqual($0 as? StageError, .malformed)
        }
    }
}

final class RuleTests: XCTestCase {
    func testDecisions() {
        XCTAssertEqual(StageRules.decide(ViewMessage(v: 4, visible: true, src: "/p/x.jpg"), shown: 5), .ignore)
        XCTAssertEqual(StageRules.decide(ViewMessage(v: 5, visible: false, src: nil), shown: 5), .blankAndAck(5))
        XCTAssertEqual(StageRules.decide(ViewMessage(v: 6, visible: true, src: "/p/Ab-9_z.jpg"), shown: 5),
                       .fetch(path: "/p/Ab-9_z.jpg", version: 6))
        for bad in ["http://evil/p/x.jpg", "//evil/p/x.jpg", "/p/../config.jpg", "/p/x.jpg?k=1", "/p/.jpg",
                    "/q/x.jpg", "/p/x.png", "/p/a/b.jpg", "/p/%2e.jpg", nil] as [String?] {
            XCTAssertEqual(StageRules.decide(ViewMessage(v: 7, visible: true, src: bad), shown: 5), .blankNoAck,
                           String(describing: bad))
        }
    }

    func testHello() throws {
        let h = try StageRules.decode(hello: Data(#"{"protocol":1,"endpoint":"stage-tv","blank_after_s":3.0}"#.utf8))
        XCTAssertEqual(h.endpoint, "stage-tv")
        XCTAssertEqual(StageRules.blankAfter(h), 3)
        XCTAssertEqual(StageRules.blankAfter(Hello(protocol: 1, endpoint: "x", blank_after_s: nil)), 3)
        XCTAssertEqual(StageRules.blankAfter(Hello(protocol: 1, endpoint: "x", blank_after_s: 3600)), 30)
        XCTAssertEqual(StageRules.blankAfter(Hello(protocol: 1, endpoint: "x", blank_after_s: -1)), 3)
        XCTAssertThrowsError(try StageRules.decode(hello: Data(#"{"protocol":2,"endpoint":"x"}"#.utf8))) {
            XCTAssertEqual($0 as? StageError, .incompatible)
        }
        XCTAssertThrowsError(try StageRules.decode(hello: Data("nope".utf8))) {
            XCTAssertEqual($0 as? StageError, .malformed)
        }
    }

    func testServerAddress() {
        XCTAssertEqual(StageRules.serverAddress(" http://192.168.1.20:8766 ")?.absoluteString, "http://192.168.1.20:8766")
        XCTAssertEqual(StageRules.serverAddress("HTTP://jetson.local:8766/")?.absoluteString, "http://jetson.local:8766")
        for bad in ["192.168.1.20:8766", "ftp://x:1", "http://x:1/path", "http://u:p@x:1", "http://x:1/?k=a",
                    "http://", "javascript:alert(1)", ""] {
            XCTAssertNil(StageRules.serverAddress(bad), bad)
        }
    }

    func testRequestsNeverLeaveTheServer() {
        let s = URL(string: "http://192.168.1.20:8766")!
        XCTAssertEqual(StageRules.url("/hello", on: s)?.absoluteString, "http://192.168.1.20:8766/hello")
        XCTAssertNil(StageRules.url("//evil.example/x", on: s))
        XCTAssertNil(StageRules.url("http://evil.example/x", on: s))
        XCTAssertNil(StageRules.url("hello", on: s))
    }

    func testBackoffMatchesTheReferenceClient() {
        var b = Backoff()
        XCTAssertEqual((0..<7).map { _ in b.next() }, [0.5, 1, 2, 4, 5, 5, 5])
        b.reset()
        XCTAssertEqual(b.next(), 0.5)
        b.longest()
        XCTAssertEqual(b.next(), 5)
    }
}

final class FakeTransport: HTTPTransport {
    var replies: [(Int, String)]
    var sent: [HTTPExchange] = []

    init(_ replies: [(Int, String)]) { self.replies = replies }

    func send(_ exchange: HTTPExchange) async throws -> (status: Int, body: Data) {
        sent.append(exchange)
        let (s, b) = replies.removeFirst()
        return (s, Data(b.utf8))
    }
}

final class PairingTests: XCTestCase {
    func testPairingHappyPath() async throws {
        let t = FakeTransport([
            (201, #"{"id":"rid1","code":"042917","poll":"secret-poll-token","expires_in":600,"protocol":1}"#),
            (200, #"{"state":"pending","expires_in":590}"#),
            (200, #"{"state":"approved","key":"0123456789abcdef0123","endpoint":"stage-tv"}"#),
        ])
        let c = PairingClient(transport: t, kind: "tvos", label: "Apple TV")
        let ticket = try await c.begin()
        XCTAssertEqual(ticket.displayCode, "042 917")
        let first = try await c.status(ticket)
        XCTAssertEqual(first, .pending(expiresIn: 590))
        let second = try await c.status(ticket)
        XCTAssertEqual(second, .approved(key: "0123456789abcdef0123", endpoint: "stage-tv"))
        XCTAssertEqual(t.sent[0].method, "POST")
        XCTAssertEqual(t.sent[0].path, "/pair")
        let body = try JSONSerialization.jsonObject(with: t.sent[0].body!) as! [String: String]
        XCTAssertEqual(body, ["kind": "tvos", "label": "Apple TV"])
        XCTAssertEqual(t.sent[1].path, "/pair/status?id=rid1")
        XCTAssertEqual(t.sent[1].headers[StageProtocol.pairTokenHeader], "secret-poll-token")
        for e in t.sent { XCTAssertFalse(e.path.contains("secret-poll-token")) }   // never in a URL
    }

    func testRefusals() async {
        let cases: [(Int, String, PairError)] = [
            (403, #"{"error":"pairing_closed","message":"Pairing is closed."}"#, .closed("Pairing is closed.")),
            (429, #"{"error":"busy","message":"Too many."}"#, .busy("Too many.")),
            (400, #"{"error":"bad_kind","message":"kind is one of"}"#, .refused("kind is one of")),
            (201, #"{"id":"r","code":"12a456","poll":"p","expires_in":600}"#, .malformed),
            (201, "not json", .malformed),
        ]
        for (status, body, expected) in cases {
            let c = PairingClient(transport: FakeTransport([(status, body)]))
            do {
                _ = try await c.begin()
                XCTFail("accepted \(body)")
            } catch {
                XCTAssertEqual(error as? PairError, expected, body)
            }
        }
    }

    func testStatusUnknownAndShortKey() async throws {
        let ticket = PairTicket(id: "r", code: "123456", poll: "p", expires_in: 600)
        let gone = try await PairingClient(transport: FakeTransport([(200, #"{"state":"unknown"}"#)])).status(ticket)
        XCTAssertEqual(gone, .unknown)
        do {
            _ = try await PairingClient(transport: FakeTransport([(200, #"{"state":"approved","key":"short"}"#)]))
                .status(ticket)
            XCTFail("a short key was accepted")
        } catch {
            XCTAssertEqual(error as? PairError, .malformed)
        }
    }

    func testTransportRefusesAnotherServer() throws {
        let tr = URLSessionTransport(server: URL(string: "http://127.0.0.1:8766")!)
        XCTAssertThrowsError(try tr.request(HTTPExchange(method: "GET", path: "//evil.example/hello")))
        let r = try tr.request(HTTPExchange(method: "GET", path: "/hello", headers: ["X-Display-Key": "k"]))
        XCTAssertEqual(r.url?.absoluteString, "http://127.0.0.1:8766/hello")
        XCTAssertEqual(r.value(forHTTPHeaderField: "X-Display-Key"), "k")
        XCTAssertEqual(r.value(forHTTPHeaderField: "Cache-Control"), "no-store")
    }
}
