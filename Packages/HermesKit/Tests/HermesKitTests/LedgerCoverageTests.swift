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
        let summary = LedgerCoverage.summary(gaps, gateway: { $0 }, bot: { $0.profileID ?? "" })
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
        #expect(LedgerCoverage.summary(gaps, gateway: { _ in "Box" }, bot: { _ in "Writer" }) == "Box · Writer: 1 chat couldn't be checked.")
    }

    @Test func aScanForAnUnlistedSourceStillCounts() {
        let gaps = LedgerCoverage.gaps(sources: [], scans: [coder: .chats(failed: 0, state: .error)])
        #expect(gaps.map(\.id) == [coder])
        #expect(LedgerCoverage.summary(gaps, gateway: { _ in "Box" }, bot: { _ in "Coder" }) == "Box · Coder: its chats couldn't be listed.")
    }

    @Test func longListsNameTheFirstSourcesAndCountTheRest() {
        let sources = (1...5).map { LedgerSource(id: .init(gatewayID: "g\($0)", profileID: nil), state: .notAuthorized) }
        let summary = LedgerCoverage.summary(LedgerCoverage.gaps(sources: sources, scans: [:]), gateway: { $0 }, bot: { $0.profileID ?? "" })
        #expect(summary == "g1 needs a sign-in with access; g2 needs a sign-in with access; g3 needs a sign-in with access; 2 more couldn't be checked.")
    }

    // Goku's line (2026-12-09): the box reported a Bot oracle doesn't serve as refused, and the
    // Mac's three Bots as offline although mac answered its profile list.
    @Test func botsOfOneGatewayThatFailedAlikeShareOnePhrase() {
        let sources = [
            LedgerSource(id: .init(gatewayID: "oracle", profileID: "default"), state: .live),
            LedgerSource(id: .init(gatewayID: "oracle", profileID: "private"), state: .notAuthorized),
            LedgerSource(id: .init(gatewayID: "mac", profileID: "default"), state: .offline),
            LedgerSource(id: .init(gatewayID: "mac", profileID: "freeworker"), state: .offline),
            LedgerSource(id: .init(gatewayID: "mac", profileID: "poke-mac"), state: .offline),
        ]
        let gaps = LedgerCoverage.gaps(sources: sources, scans: [:])
        let summary = LedgerCoverage.summary(gaps, gateway: { $0 }, bot: { $0.profileID ?? "" })
        #expect(summary == "oracle · private refused access; mac: default, freeworker, and poke-mac didn't answer.")
    }

    @Test func aGatewayThatDidNotAnswerIsStillOffline() {
        let gaps = LedgerCoverage.gaps(sources: [LedgerSource(id: mac, state: .offline)], scans: [:])
        #expect(LedgerCoverage.summary(gaps, gateway: { $0 }, bot: { _ in "" }) == "mac is offline.")
    }

    @Test func groupedBotsCountOnceTowardTheLimit() {
        let sources = ["a", "b"].map { LedgerSource(id: .init(gatewayID: "mac", profileID: $0), state: .offline) }
            + (1...3).map { LedgerSource(id: .init(gatewayID: "g\($0)", profileID: nil), state: .error) }
        let summary = LedgerCoverage.summary(LedgerCoverage.gaps(sources: sources, scans: [:]),
                                             gateway: { $0 }, bot: { $0.profileID ?? "" })
        #expect(summary == "mac: a and b didn't answer; g1 couldn't be checked; g2 couldn't be checked; 1 more couldn't be checked.")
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
