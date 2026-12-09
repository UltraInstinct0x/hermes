import HermesKit
import SwiftUI

/// The active choice stays visible after the menu closes, above the same surfaced rows in both tabs.
/// On iPhone the pills at the list's top show it instead (`NeoListPillsRow`).
struct InboxFilterSummary: View {
    @Bindable var workspace: BotWorkspace
    let bots: Bool

    @Environment(\.sidebarIsCompact) private var isCompact

    private var filter: InboxFilter { bots ? workspace.botInboxFilter : workspace.inboxFilter }

    var body: some View {
        if filter != .all, !isCompact {
            HStack(alignment: .center, spacing: 12) {
                Image(systemName: filter.symbol)
                    .font(.title3)
                    .foregroundStyle(filter == .needsYou ? Theme.warning : Theme.primaryText)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 3) {
                    Text(filter.title)
                        .font(.headline)
                        .foregroundStyle(Theme.primaryText)
                        .accessibilityAddTraits(.isHeader)
                    Text(bots ? String(localized: "Bots and group chats") : workspace.inboxShow.title)
                        .font(.footnote)
                        .foregroundStyle(Theme.secondaryText)
                }
                Spacer(minLength: 0)
                Button {
                    if bots { workspace.botInboxFilter = .all } else { workspace.inboxFilter = .all }
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .font(.title3)
                        .foregroundStyle(Theme.secondaryText)
                        .frame(minWidth: 44, minHeight: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Clear filter")
                .accessibilityIdentifier("inbox.filter.clear")
            }
            .padding(.top, 16)
            .padding(.bottom, 8)
            .modifier(SidebarRowInsets())
        }
    }
}
