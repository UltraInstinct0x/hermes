import Foundation
import Testing
@testable import HermesKit

struct LedgerCoverageTests {
    private let mac = LedgerSource.ID(gatewayID: "mac", profileID: nil)
    private let writer = LedgerSource.ID(gatewayID: "box", profileID: "writer")
    private let coder = LedgerSource.ID(gatewayID: "box", profileID: "coder")

    @Test func unreadableSourcesAndFailedChatScansAreBothNamed() {
        let sources = [
            LedgerSource(id: writer, state: .live),
            LedgerSource(id: mac, state: .offline),
            LedgerSource(id: coder, state: .unsupported),
        ]
        let gaps = LedgerCoverage.gaps(sources: sources, scans: [writer: .chats(failed: 2, state: .error)])
        #expect(gaps.map(\.id) == [writer, mac])
        #expect(gaps.map(\.state) == [.error, .offline])
        let summary = LedgerCoverage.summary(gaps) { id in id.profileID.map { "\(id.gatewayID) · \($0)" } ?? id.gatewayID }
        #expect(summary == "box · writer: 2 chats couldn't be checked; mac is offline.")
    }

    @Test func checkedSourcesLeaveNoGap() {
        let sources = [LedgerSource(id: writer, state: .live), LedgerSource(id: coder, state: .unsupported)]
        #expect(LedgerCoverage.gaps(sources: sources, scans: [:]).isEmpty)
    }

    @Test func aChatScanSaysMoreThanTheStateItProduced() {
        // A direct read reports a failed scan as the source's own state; the scan's count wins.
        let gaps = LedgerCoverage.gaps(sources: [LedgerSource(id: writer, state: .offline)],
                                       scans: [writer: .chats(failed: 1, state: .offline)])
        #expect(gaps == [LedgerCoverageGap(id: writer, reason: .chats(failed: 1, state: .offline))])
        #expect(LedgerCoverage.summary(gaps) { _ in "Writer" } == "Writer: 1 chat couldn't be checked.")
    }

    @Test func aScanForAnUnlistedSourceStillCounts() {
        let gaps = LedgerCoverage.gaps(sources: [], scans: [coder: .chats(failed: 0, state: .error)])
        #expect(gaps.map(\.id) == [coder])
        #expect(LedgerCoverage.summary(gaps) { _ in "Coder" } == "Coder: its chats couldn't be listed.")
    }

    @Test func longListsNameTheFirstSourcesAndCountTheRest() {
        let sources = (1...5).map { LedgerSource(id: .init(gatewayID: "g\($0)", profileID: nil), state: .notAuthorized) }
        let summary = LedgerCoverage.summary(LedgerCoverage.gaps(sources: sources, scans: [:])) { $0.gatewayID }
        #expect(summary == "g1 needs a sign-in with access; g2 needs a sign-in with access; g3 needs a sign-in with access; 2 more couldn't be checked.")
    }

    @Test func scanCountsEveryChatThatCouldNotBeChecked() async throws {
        let scan = try await RequestLedgerClient.scanLegacyRequests(source: writer) { method, params in
            if method == "session.list" {
                return .object(["sessions": .array(["a", "b", "c"].map { .object(["id": .string($0)]) })])
            }
            if params["session_id"] != .string("b") { throw URLError(.timedOut) }
            return .object([:])
        }
        #expect(scan.failure == .offline)
        #expect(scan.failedSessions == 2)
    }
}
