// Server-sent events, read byte by byte. An event ends at an empty line; reading by lines can skip it, so
// this parser never relies on a line sequence.

import Foundation

public struct ServerEvent: Equatable {
    public let name: String
    public let data: String

    public init(name: String, data: String) {
        self.name = name
        self.data = data
    }
}

public struct EventParser {
    private var line: [UInt8] = []
    private var name = "message"
    private var data = ""

    public init() {}

    /// Feeds bytes; returns the events they complete. Throws `StageError.malformed` for an over-long line.
    public mutating func feed<S: Sequence>(_ bytes: S) throws -> [ServerEvent] where S.Element == UInt8 {
        var out: [ServerEvent] = []
        for b in bytes {
            if let e = try feed(byte: b) { out.append(e) }
        }
        return out
    }

    public mutating func feed(byte b: UInt8) throws -> ServerEvent? {
        if b != 0x0A {
            line.append(b)
            if line.count > StageProtocol.maxLine { throw StageError.malformed }
            return nil
        }
        var text = String(decoding: line, as: UTF8.self)
        if text.hasSuffix("\r") { text.removeLast() }
        line.removeAll(keepingCapacity: true)
        if text.isEmpty {
            defer { name = "message"; data = "" }
            return data.isEmpty ? nil : ServerEvent(name: name, data: data)
        }
        if text.hasPrefix(":") { return nil }                     // a comment line
        if text.hasPrefix("event:") {
            name = text.dropFirst(6).trimmingCharacters(in: .whitespaces)
        } else if text.hasPrefix("data:") {
            data += (data.isEmpty ? "" : "\n") + text.dropFirst(5).trimmingCharacters(in: .whitespaces)
        }
        return nil
    }

    public static func view(_ event: ServerEvent) -> ViewMessage? {
        guard event.name == "view", let raw = event.data.data(using: .utf8) else { return nil }
        return try? JSONDecoder().decode(ViewMessage.self, from: raw)
    }
}
