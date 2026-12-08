import HermesKit
import SwiftUI

struct NeoBotRosterContent<GroupRow: View, BotRow: View, HiddenToggle: View>: View {
    let roster: BotRoster
    let workspace: BotWorkspace
    let query: String
    let showsHidden: Bool
    let groupRow: (GroupRoom) -> GroupRow
    let botRow: (BotProfile) -> BotRow
    let hiddenToggle: (Int) -> HiddenToggle

    @Environment(AppModel.self) private var app
    @Environment(WindowRouter.self) private var router: WindowRouter?

    var body: some View {
        let requests = workspace.botInboxFilter == .needsYou
            ? app.needsYou.pendingRows(in: workspace, app: app, matching: query) : []
        let represented = Set(requests.map { $0.profileID ?? $0.profile })
        let visible = workspace.inboxBots.filter { $0.matchesInboxQuery(query) && !represented.contains($0.name) }
        let hidden = workspace.botInboxFilter == .all ? roster.hiddenBots.filter { $0.matchesInboxQuery(query) } : []
        Group {
            if workspace.botInboxFilter == .needsYou {
                NeedsYouRows(app: app, windowID: router?.windowID, pendingRows: requests)
            }
            let rooms = workspace.inboxGroups.filter { query.isEmpty || $0.name.localizedCaseInsensitiveContains(query) }
            if !visible.isEmpty || !rooms.isEmpty {
                if workspace.botInboxFilter == .all {
                    SidebarSectionTitle(title: String(localized: "Your Bots"))
                }
                ForEach(rooms) { room in
                    groupRow(room)
                }
                ForEach(visible) { bot in
                    botRow(bot)
                }
            }
            if workspace.botInboxFilter != .all, visible.isEmpty, rooms.isEmpty, requests.isEmpty, roster.state.isOnline {
                Group {
                    if query.isEmpty {
                        CaughtUpState(filter: workspace.botInboxFilter, bots: true)
                    } else {
                        Text("No Bots match “\(query)”")
                            .font(.headline)
                            .foregroundStyle(Theme.secondaryText)
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 24)
                    }
                }
                .modifier(SidebarRowInsets())
                .accessibilityIdentifier("bots.filter.empty")
            }
            if !hidden.isEmpty {
                hiddenToggle(hidden.count)
                if showsHidden || !query.isEmpty {
                    ForEach(hidden) { bot in
                        botRow(bot)
                    }
                }
            }
        }
        .task(id: workspace.botInboxFilter == .needsYou ? app.needsYou.snapshot?.open.map(\.id) : nil) {
            guard workspace.botInboxFilter == .needsYou else { return }
            for row in app.needsYou.snapshot?.open ?? [] { await app.needsYou.loadRequestNames(row) }
        }
    }
}
