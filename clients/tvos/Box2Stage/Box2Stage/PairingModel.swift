// Pairing, step by step, for the setup screen (the exchange itself is Box2StageCore's PairingClient).

import Box2StageCore
import Combine
import Foundation

@MainActor
final class PairingModel: ObservableObject {
    enum Phase: Equatable {
        case idle
        case asking
        case showing(code: String, left: Int)
        case paired(endpoint: String)
        case failed(String)
    }

    @Published private(set) var phase = Phase.idle
    private var task: Task<Void, Never>?

    func start(server: URL, label: String, onKey: @escaping (String) -> Bool) {
        cancel()
        phase = .asking
        task = Task { [weak self] in
            let client = PairingClient(transport: URLSessionTransport(server: server), kind: "tvos", label: label)
            do {
                let ticket = try await client.begin()
                let deadline = Date().addingTimeInterval(Double(ticket.expires_in))
                while !Task.isCancelled, Date() < deadline {
                    self?.phase = .showing(code: ticket.displayCode, left: Int(deadline.timeIntervalSinceNow))
                    try? await Task.sleep(nanoseconds: 1_000_000_000)
                    switch try? await client.status(ticket) {
                    case .approved(let key, let endpoint):
                        guard onKey(key) else {
                            self?.phase = .failed("The key could not be stored on this Apple TV.")
                            return
                        }
                        self?.phase = .paired(endpoint: endpoint)
                        return
                    case .unknown:
                        self?.phase = .failed("The request expired or was refused. Start again.")
                        return
                    default:
                        continue
                    }
                }
                if !Task.isCancelled { self?.phase = .failed("Nobody approved the code in time. Start again.") }
            } catch PairError.closed {
                self?.phase = .failed("Pairing is closed. In the Control Center open Stage screens, press "
                                      + "\"Open pairing for 10 minutes\", then try again.")
            } catch PairError.busy(let m), PairError.refused(let m) {
                self?.phase = .failed(m)
            } catch {
                self?.phase = .failed("No answer from the Box2 server. Check the address and the network.")
            }
        }
    }

    func cancel() {
        task?.cancel()
        task = nil
        if case .showing = phase { phase = .idle }
        if case .asking = phase { phase = .idle }
    }
}
