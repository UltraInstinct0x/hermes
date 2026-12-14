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
        // Widget questions for the gateway's listed Bots, as the hub shows them (`docs/neo-requests.md`).
        let listed = Set((roster.visibleBots).filter { $0.matchesInboxQuery(query) }.map(\.name))
        let widgets = workspace.botInboxFilter == .needsYou
            ? app.needsYouWidgets.requests(in: workspace, profiles: listed) : []
        let widgetReceipts = workspace.botInboxFilter == .needsYou
            ? app.needsYouWidgets.receipts.filter { $0.id.gateway == workspace.id && listed.contains($0.request.profile ?? "default") } : []
        let represented = Set(requests.map { $0.profileID ?? $0.profile } + widgets.map { $0.profile ?? "default" })
        let visible = workspace.inboxBots.filter { $0.matchesInboxQuery(query) && !represented.contains($0.name) }
        let hidden = workspace.botInboxFilter == .all ? roster.hiddenBots.filter { $0.matchesInboxQuery(query) } : []
        Group {
            if workspace.botInboxFilter == .needsYou {
                NeedsYouRows(app: app, windowID: router?.windowID, pendingRows: requests)
                ForEach(widgets) { request in
                    NeedsYouWidgetCard(app: app, request: request, windowID: router?.windowID)
                        .modifier(SidebarRowInsets())
                }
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
            if workspace.botInboxFilter != .all, visible.isEmpty, rooms.isEmpty, requests.isEmpty, widgets.isEmpty, roster.state.isOnline {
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
            if !widgetReceipts.isEmpty {
                SidebarSectionTitle(title: String(localized: "Earlier"))
                ForEach(widgetReceipts) { receipt in
                    NeedsYouWidgetReceipt(app: app, receipt: receipt, windowID: router?.windowID)
                        .modifier(SidebarRowInsets())
                }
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
