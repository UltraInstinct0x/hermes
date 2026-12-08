import Foundation
import HermesKit

extension InboxFilter {
    var symbol: String {
        switch self {
        case .all: "tray"
        case .unread: "envelope.badge"
        case .needsYou: "hand.raised"
        case .running: "bolt"
        }
    }
}

extension BotProfile {
    func matchesInboxQuery(_ query: String) -> Bool {
        query.isEmpty || title.localizedCaseInsensitiveContains(query)
            || handle.localizedCaseInsensitiveContains(query)
            || (role?.localizedCaseInsensitiveContains(query) ?? false)
    }
}
