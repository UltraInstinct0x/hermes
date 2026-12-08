import Foundation

public enum RequestHistory {
    public enum Owner: Sendable {
        case direct(UUID)
        case federated(installID: String?)

        public func matches(removedGateway: UUID, removedInstallID: String?) -> Bool {
            switch self {
            case .direct(let owner): owner == removedGateway
            case .federated(let installID): installID != nil && installID == removedInstallID
            }
        }
    }

    public struct Entry: Identifiable, Sendable {
        public let row: LedgerRow
        public let date: Date
        public var id: LedgerRow.ID { row.id }

        public init(row: LedgerRow, date: Date) {
            self.row = row
            self.date = date
        }
    }

    public enum Day: CaseIterable, Sendable {
        case today, yesterday, earlier

        public init(date: Date, now: Date, calendar: Calendar) {
            if calendar.isDate(date, inSameDayAs: now) {
                self = .today
            } else if let yesterday = calendar.date(byAdding: .day, value: -1, to: now),
                      calendar.isDate(date, inSameDayAs: yesterday) {
                self = .yesterday
            } else {
                self = .earlier
            }
        }
    }

    public static func entries(local: [Entry], recent: [LedgerRow], earlier: [LedgerRow]) -> [Entry] {
        var rows = local
        var ids = Set(local.map(\.id))
        for row in recent + earlier where row.state != "open" {
            guard ids.insert(row.id).inserted,
                  !rows.contains(where: { $0.row.representsSameRequest(as: row) }) else { continue }
            let date = Date(timeIntervalSince1970: row.settledAt ?? row.answeredAt ?? row.createdAt)
            rows.append(Entry(row: row, date: date))
        }
        return rows.sorted { $0.date > $1.date }
    }
}
