import Foundation

/// A request source Needs You couldn't fully check on its last read (`docs/neo-requests.md`,
/// Needs You). Either the box reported the source itself as unreachable, refused or failing, or
/// the source answered but some of its chats couldn't be scanned for open requests. One unreadable
/// chat keeps its source unchecked: an unreachable chat never counts as an empty one.
public struct LedgerCoverageGap: Identifiable, Sendable, Equatable {
    public enum Reason: Sendable, Equatable {
        /// The source itself couldn't be read.
        case source(LedgerSource.State)
        /// The source answered, but `failed` of its chats couldn't be checked; 0 means its chat
        /// list couldn't be read at all.
        case chats(failed: Int, state: LedgerSource.State)
    }

    public let id: LedgerSource.ID
    public let reason: Reason

    public init(id: LedgerSource.ID, reason: Reason) {
        self.id = id
        self.reason = reason
    }

    /// The state Setup shows for this source.
    public var state: LedgerSource.State {
        switch reason {
        case .source(let state), .chats(_, let state): state
        }
    }
}

public enum LedgerCoverage {
    /// Every gap, once per source, in the order the sources were reported. A chat scan's reason
    /// wins over the source's state: it says more (a direct read reports a failed scan as the
    /// source's state).
    public static func gaps(sources: [LedgerSource], scans: [LedgerSource.ID: LedgerCoverageGap.Reason]) -> [LedgerCoverageGap] {
        var seen: Set<LedgerSource.ID> = []
        var gaps: [LedgerCoverageGap] = []
        for source in sources {
            let reason = scans[source.id]
                ?? (source.state == .live || source.state == .unsupported ? nil : .source(source.state))
            guard let reason, seen.insert(source.id).inserted else { continue }
            gaps.append(LedgerCoverageGap(id: source.id, reason: reason))
        }
        for id in scans.keys.sorted(by: order) where seen.insert(id).inserted {
            gaps.append(LedgerCoverageGap(id: id, reason: scans[id]!))
        }
        return gaps
    }

    /// One sentence naming what couldn't be checked, for the hub's coverage note. `gateway` labels
    /// a gateway and `bot` a source's Bot, the way Setup does. Bots of one gateway that failed the
    /// same way share one phrase ("mac: default and freeworker didn't answer"). At most `limit`
    /// phrases are written; the sources left over are counted.
    public static func summary(
        _ gaps: [LedgerCoverageGap], limit: Int = 3,
        gateway: (String) -> String, bot: (LedgerSource.ID) -> String
    ) -> String {
        guard !gaps.isEmpty else { return String(localized: "Every request source was checked.") }
        var groups: [[LedgerCoverageGap]] = []
        for gap in gaps {
            if case .source = gap.reason, gap.id.profileID != nil,
               let index = groups.firstIndex(where: { group in
                   guard let first = group.first, case .source = first.reason, first.id.profileID != nil else { return false }
                   return first.id.gatewayID == gap.id.gatewayID && first.reason == gap.reason
               }) {
                groups[index].append(gap)
            } else {
                groups.append([gap])
            }
        }
        var parts: [String] = []
        var named = 0
        for group in groups.prefix(limit) {
            named += group.count
            if group.count == 1, let gap = group.first {
                let name = gap.id.profileID == nil ? gateway(gap.id.gatewayID) : "\(gateway(gap.id.gatewayID)) · \(bot(gap.id))"
                parts.append(phrase(gap, name: name))
            } else if let first = group.first {
                let bots = group.map { bot($0.id) }.formatted(.list(type: .and))
                parts.append(String(localized: "\(gateway(first.id.gatewayID)): \(phrase(first.reason, many: bots))"))
            }
        }
        let rest = gaps.count - named
        if rest > 0 { parts.append(String(localized: "\(rest) more couldn't be checked")) }
        return parts.joined(separator: "; ") + "."
    }

    static func phrase(_ gap: LedgerCoverageGap, name: String) -> String {
        switch gap.reason {
        // A gateway that didn't answer its profile list is offline. A profile on a gateway that
        // did answer only didn't answer its own read in time (the box's shared timeout).
        case .source(.offline) where gap.id.profileID == nil: String(localized: "\(name) is offline")
        case .source(.offline): String(localized: "\(name) didn't answer")
        case .source(.notAuthorized) where gap.id.profileID == nil: String(localized: "\(name) needs a sign-in with access")
        // A Bot the gateway refused. Not a sign-in: the gateway's sign-in reached its other Bots.
        case .source(.notAuthorized): String(localized: "\(name) refused access")
        case .source: String(localized: "\(name) couldn't be checked")
        case .chats(0, _): String(localized: "\(name): its chats couldn't be listed")
        case .chats(1, _): String(localized: "\(name): 1 chat couldn't be checked")
        case .chats(let failed, _): String(localized: "\(name): \(failed) chats couldn't be checked")
        }
    }

    /// Several Bots of one gateway that failed the same way, named in `bots`.
    static func phrase(_ reason: LedgerCoverageGap.Reason, many bots: String) -> String {
        switch reason {
        case .source(.offline): String(localized: "\(bots) didn't answer")
        case .source(.notAuthorized): String(localized: "\(bots) refused access")
        default: String(localized: "\(bots) couldn't be checked")
        }
    }

    private static func order(_ lhs: LedgerSource.ID, _ rhs: LedgerSource.ID) -> Bool {
        (lhs.gatewayID, lhs.profileID ?? "") < (rhs.gatewayID, rhs.profileID ?? "")
    }
}
