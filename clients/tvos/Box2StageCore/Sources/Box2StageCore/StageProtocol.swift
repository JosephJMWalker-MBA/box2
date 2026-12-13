// Performer display protocol, version 1 (docs/design/PERFORMER_DISPLAY_PROTOCOL.md): the fixed rules every
// stage screen follows, the same as tools/programming/display_client.py. Foundation only, so the rules are
// compiled and tested on Linux as well as in the tvOS app.

import Foundation

public enum StageProtocol {
    public static let version = 1
    /// Seconds to wait before each reconnection attempt; the last value repeats.
    public static let backoff: [Double] = [0.5, 1, 2, 4, 5]
    public static let keyHeader = "X-Display-Key"
    public static let pairTokenHeader = "X-Pair-Token"
    /// The longest event line accepted; a longer one ends the stream (and blanks the screen).
    public static let maxLine = 65_536
    /// Used when the server does not say how long a quiet stream may last.
    public static let defaultBlankAfter: Double = 3
}

public struct Hello: Decodable, Equatable {
    public let `protocol`: Int
    public let endpoint: String
    public let blank_after_s: Double?

    public init(protocol p: Int, endpoint: String, blank_after_s: Double?) {
        self.protocol = p
        self.endpoint = endpoint
        self.blank_after_s = blank_after_s
    }
}

/// One `view` event: what the screen should show now. Not named `View`, which would hide SwiftUI's `View`.
public struct ViewMessage: Decodable, Equatable {
    public let v: Int
    public let visible: Bool
    public let src: String?

    public init(v: Int, visible: Bool, src: String?) {
        self.v = v
        self.visible = visible
        self.src = src
    }
}

public enum StageError: Error, Equatable {
    case refused        // 403: the key was revoked or is wrong
    case incompatible   // the server speaks another protocol version
    case malformed
}

/// What to do with a `view` event, given the version already on screen.
public enum ViewAction: Equatable {
    case ignore                         // older than what is shown: a late event never replaces a newer picture
    case blankAndAck(Int)               // the program hid the picture: go black, then acknowledge
    case fetch(path: String, version: Int)
    case blankNoAck                     // an address this screen will not fetch: go black, acknowledge nothing
}

public enum StageRules {
    public static func decode(hello data: Data) throws -> Hello {
        guard let h = try? JSONDecoder().decode(Hello.self, from: data) else { throw StageError.malformed }
        guard h.protocol == StageProtocol.version else { throw StageError.incompatible }
        return h
    }

    public static func blankAfter(_ hello: Hello) -> Double {
        guard let s = hello.blank_after_s, s.isFinite, s > 0 else { return StageProtocol.defaultBlankAfter }
        return min(s, 30)
    }

    public static func decide(_ view: ViewMessage, shown: Int) -> ViewAction {
        if view.v < shown { return .ignore }
        if !view.visible { return .blankAndAck(view.v) }
        guard let src = view.src, isPicturePath(src) else { return .blankNoAck }
        return .fetch(path: src, version: view.v)
    }

    /// Only `/p/<token>.jpg` on the same server: never another host, another path, a query or a parent folder.
    public static func isPicturePath(_ src: String) -> Bool {
        guard src.hasPrefix("/p/"), src.hasSuffix(".jpg") else { return false }
        let token = src.dropFirst(3).dropLast(4)
        guard !token.isEmpty, token.count <= 128 else { return false }
        return token.unicodeScalars.allSatisfy { c in
            (c >= "a" && c <= "z") || (c >= "A" && c <= "Z") || (c >= "0" && c <= "9") || c == "-" || c == "_"
        }
    }

    /// The address the owner types: `http(s)://HOST:PORT`, nothing else (no path, query, user or password).
    public static func serverAddress(_ text: String) -> URL? {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let c = URLComponents(string: t), let scheme = c.scheme?.lowercased(), ["http", "https"].contains(scheme),
              let host = c.host, !host.isEmpty, c.user == nil, c.password == nil, c.query == nil, c.fragment == nil,
              c.path.isEmpty || c.path == "/" else { return nil }
        var out = URLComponents()
        out.scheme = scheme
        out.host = host
        out.port = c.port
        return out.url
    }

    /// A request URL for `path` on `server`, refused if it would leave that server.
    public static func url(_ path: String, on server: URL) -> URL? {
        guard path.hasPrefix("/"), !path.hasPrefix("//"),
              let url = URL(string: path, relativeTo: server)?.absoluteURL,
              url.scheme == server.scheme, url.host == server.host, url.port == server.port else { return nil }
        return url
    }
}

/// Reconnection delays: grows on each failure, back to the start after a stream that worked.
public struct Backoff {
    public private(set) var attempt = 0

    public init() {}

    public mutating func next() -> Double {
        let d = StageProtocol.backoff[min(attempt, StageProtocol.backoff.count - 1)]
        attempt += 1
        return d
    }

    public mutating func reset() { attempt = 0 }

    /// A refused key or another protocol version will not fix itself quickly: wait the longest.
    public mutating func longest() { attempt = StageProtocol.backoff.count - 1 }
}
