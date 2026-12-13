// Pairing a stage screen without typing a key (tools/programming/endpoints.py):
//
// 1. the owner opens pairing in the Control Center (Stage screens) for 10 minutes;
// 2. the screen asks: POST /pair {"kind", "label"} -> {id, code, poll, expires_in};
// 3. the screen shows the six-digit code in large type; the owner types it in the Control Center;
// 4. the screen polls GET /pair/status?id=ID with the poll token in a header, and receives its key once.
//
// The poll token and the key never go in a URL. The code is only a confirmation that the owner is looking at
// this screen: it is never a secret the screen sends back.

import Foundation

public struct PairTicket: Decodable, Equatable {
    public let id: String
    public let code: String
    public let poll: String
    public let expires_in: Int

    public init(id: String, code: String, poll: String, expires_in: Int) {
        self.id = id
        self.code = code
        self.poll = poll
        self.expires_in = expires_in
    }

    /// "123 456": easier to read across a stage.
    public var displayCode: String {
        guard code.count == 6 else { return code }
        return "\(code.prefix(3)) \(code.suffix(3))"
    }
}

public enum PairState: Equatable {
    case pending(expiresIn: Int)
    case approved(key: String, endpoint: String)
    case unknown            // expired, refused, or collected already: start again
}

public enum PairError: Error, Equatable {
    case closed(String)     // pairing is not open in the Control Center
    case busy(String)       // too many screens waiting
    case refused(String)    // any other refusal, with the server's message
    case malformed
}

/// One HTTP exchange, so the client is tested without a network and used with URLSession in the app.
public struct HTTPExchange: Equatable {
    public var method: String
    public var path: String
    public var headers: [String: String]
    public var body: Data?

    public init(method: String, path: String, headers: [String: String] = [:], body: Data? = nil) {
        self.method = method
        self.path = path
        self.headers = headers
        self.body = body
    }
}

public protocol HTTPTransport {
    func send(_ exchange: HTTPExchange) async throws -> (status: Int, body: Data)
}

public struct PairingClient {
    public let transport: HTTPTransport
    public let kind: String
    public let label: String

    public init(transport: HTTPTransport, kind: String = "tvos", label: String = "Apple TV") {
        self.transport = transport
        self.kind = kind
        self.label = String(label.prefix(40))
    }

    public func begin() async throws -> PairTicket {
        let body = try JSONSerialization.data(withJSONObject: ["kind": kind, "label": label])
        let (status, data) = try await transport.send(HTTPExchange(
            method: "POST", path: "/pair", headers: ["Content-Type": "application/json"], body: body))
        if status == 201 {
            guard let t = try? JSONDecoder().decode(PairTicket.self, from: data),
                  t.code.count == 6, t.code.allSatisfy({ $0.isASCII && $0.isNumber }), !t.poll.isEmpty, !t.id.isEmpty
            else { throw PairError.malformed }
            return t
        }
        let reply = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
        let message = (reply["message"] as? String) ?? "The Jetson refused (HTTP \(status))."
        switch reply["error"] as? String {
        case "pairing_closed": throw PairError.closed(message)
        case "busy": throw PairError.busy(message)
        default: throw PairError.refused(message)
        }
    }

    public func status(_ ticket: PairTicket) async throws -> PairState {
        var q = URLComponents()
        q.path = "/pair/status"
        q.queryItems = [URLQueryItem(name: "id", value: ticket.id)]
        guard let path = q.string else { throw PairError.malformed }
        let (status, data) = try await transport.send(HTTPExchange(
            method: "GET", path: path, headers: [StageProtocol.pairTokenHeader: ticket.poll]))
        guard status == 200, let reply = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            throw PairError.malformed
        }
        switch reply["state"] as? String {
        case "pending":
            return .pending(expiresIn: (reply["expires_in"] as? Int) ?? 0)
        case "approved":
            guard let key = reply["key"] as? String, key.count >= 16 else { throw PairError.malformed }
            return .approved(key: key, endpoint: (reply["endpoint"] as? String) ?? "")
        default:
            return .unknown
        }
    }
}
