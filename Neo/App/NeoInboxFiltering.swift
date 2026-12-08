import Foundation
import HermesKit

extension BotWorkspace {
    var filtersBots: Bool { sidebarMode == .bots && roster != nil }

    /// Each tab keeps its own choice; Show only belongs to Chats.
    var sidebarFilter: InboxFilter {
        get { filtersBots ? botInboxFilter : inboxFilter }
        set {
            if filtersBots { botInboxFilter = newValue } else { inboxFilter = newValue }
        }
    }

    func matches(_ filter: InboxFilter, room: GroupRoom) -> Bool {
        guard let roster else { return false }
        return filter.matches(unread: unread.badge(for: UnreadStore.groupKey(room.id)).isUnread,
                              needsYou: roster.groupRooms.summary(for: room.id).needsYou,
                              running: !roster.groupRooms.workingMembers(room.id).isEmpty)
    }

    var inboxBots: [BotProfile] {
        roster?.visibleBots.filter { matches(botInboxFilter, key: UnreadStore.botKey($0.name)) } ?? []
    }

    var inboxGroups: [GroupRoom] {
        roster?.groupRooms.rooms.filter { matches(botInboxFilter, room: $0) } ?? []
    }

    func sidebarCount(for filter: InboxFilter) -> Int {
        guard filtersBots, let roster else { return count(for: filter) }
        return roster.visibleBots.filter { matches(filter, key: UnreadStore.botKey($0.name)) }.count
            + roster.groupRooms.rooms.filter { matches(filter, room: $0) }.count
    }

    var sidebarUnreadKeys: [String] {
        guard filtersBots, let roster else { return unreadChatKeys }
        let keys = roster.visibleBots.map { UnreadStore.botKey($0.name) }
            + roster.groupRooms.rooms.map { UnreadStore.groupKey($0.id) }
        return keys.filter { unread.badge(for: $0).isUnread }
    }

    var filteredBotSidebarOrder: [SidebarItem] {
        let query = searchText.trimmingCharacters(in: .whitespaces)
        return inboxGroups.filter { query.isEmpty || $0.name.localizedCaseInsensitiveContains(query) }.map { .group($0.id) }
            + inboxBots.filter { $0.matchesInboxQuery(query) }.map { .bot($0.name) }
    }
}
