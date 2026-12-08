import Foundation
import Testing
@testable import HermesKit

@Suite struct RequestHistoryTests {
    @Test func removingAFetchingGatewayKeepsReceiptsForOtherInstallations() {
        let fetchingGateway = UUID()
        let ownerGateway = UUID()
        let owner = RequestHistory.Owner.federated(installID: "owner-install")
        #expect(!owner.matches(removedGateway: fetchingGateway, removedInstallID: "fetcher-install"))
        #expect(owner.matches(removedGateway: ownerGateway, removedInstallID: "owner-install"))
        #expect(!RequestHistory.Owner.federated(installID: nil).matches(removedGateway: fetchingGateway, removedInstallID: nil))
        #expect(RequestHistory.Owner.direct(fetchingGateway).matches(removedGateway: fetchingGateway, removedInstallID: nil))
    }

    @Test func keepsLocalIdentityAndTimeWhenTheServerAddsAReceipt() throws {
        let pending = try row("ask", state: "open")
        let localDate = Date(timeIntervalSince1970: 40)
        let server = try row("ask", ledgerID: "box-ask", state: "settled", settledAt: 35)
        let otherProfile = try row("ask", ledgerID: "box-other", profile: "ops", state: "settled", settledAt: 30)
        let past = try row("past", ledgerID: "box-past", state: "answered", settledAt: 20)
        #expect(pending.id != server.id)
        let history = RequestHistory.entries(local: [.init(row: pending, date: localDate)],
                                             recent: [server, otherProfile], earlier: [past, otherProfile, pending])
        #expect(history.map(\.id) == [pending.id, otherProfile.id, past.id])
        #expect(history.map(\.date.timeIntervalSince1970) == [40, 30, 20])
    }

    @Test func groupsUsingLocalCalendarDaysInsteadOfElapsedHours() throws {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try #require(TimeZone(identifier: "America/Los_Angeles"))
        let now = try #require(calendar.date(from: DateComponents(year: 2025, month: 3, day: 10, hour: 0, minute: 15)))
        let lastNight = now.addingTimeInterval(-30 * 60)
        let twoDaysAgo = now.addingTimeInterval(-24 * 60 * 60)
        #expect(RequestHistory.Day(date: now, now: now, calendar: calendar) == .today)
        #expect(RequestHistory.Day(date: lastNight, now: now, calendar: calendar) == .yesterday)
        #expect(RequestHistory.Day(date: twoDaysAgo, now: now, calendar: calendar) == .earlier)
    }

    private func row(_ id: String, ledgerID: String? = nil, profile: String = "writer", state: String,
                     settledAt: Double? = nil) throws -> LedgerRow {
        var fields: [String: JSONValue] = [
            "request_id": .string(id), "gateway_id": .string("box"), "profile": .string(profile),
            "session_id": .string("chat"), "kind": .string("clarify"), "state": .string(state), "created_at": .number(1),
        ]
        if let ledgerID { fields["ledger_id"] = .string(ledgerID) }
        if let settledAt { fields["settled_at"] = .number(settledAt) }
        return try RequestLedgerClient.decode(.object(fields))
    }
}
