// Stand-ins for the Apple-only APIs StageModel uses (UIImage; URLSession.bytes, which Linux Foundation lacks),
// for type-checking on Linux only. Never shipped.
import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

open class UIImage {
    public init?(data: Data) { if data.isEmpty { return nil } }
}

public struct StandInBytes: AsyncSequence {
    public typealias Element = UInt8
    public struct AsyncIterator: AsyncIteratorProtocol {
        public mutating func next() async throws -> UInt8? { nil }
    }
    public func makeAsyncIterator() -> AsyncIterator { AsyncIterator() }
}

extension URLSession {
    public func bytes(for request: URLRequest) async throws -> (StandInBytes, URLResponse) {
        throw URLError(.unsupportedURL)
    }
}
