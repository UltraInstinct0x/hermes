import HermesKit
import SwiftUI

/// Neo's navigation rows above the list (`docs/neo-interface.md`, Sidebar and gateway menu). iPad
/// and Mac: Needs You, then in Bots mode New Bot and New Group Chat, then Routines, Tasks and
/// Library, with standalone boards on the Mac. All Bots and Skills are in the gateway menu.
/// On iPhone the nav's slots hold all of them, so the
/// list starts with its connection status.
struct NeoSidebarRows: View {
    let workspace: BotWorkspace
    let roster: BotRoster?
    let isCompact: Bool
    #if os(macOS)
    let standaloneBoards: [BoardInfo]
    #endif

    var body: some View {
        if !isCompact {
            if roster != nil {
                SidebarNavRow(title: "Home", symbol: "house") {
                    workspace.sidebarMode = .bots
                    workspace.pick(nil)
                }
                .accessibilityIdentifier("neoHome.sidebar")
            }
            DestinationRow(workspace: workspace, title: "Needs You", symbol: "hand.raised", item: .needsYou)
                .accessibilityIdentifier("needsYou.hub")
            if let roster {
                SidebarNavRow(title: "New Bot", symbol: "plus", shortcut: "⇧⌘N") {
                    roster.isCreatingBot = true
                }
                .disabled(!roster.isConnected)
                if roster.groupRooms.isAvailable {
                    SidebarNavRow(title: "New Group Chat", symbol: "person.3") {
                        roster.isCreatingGroup = true
                    }
                    .disabled(!roster.isConnected || roster.visibleBots.count < 2)
                }
            }
            // The gateway's scheduled jobs are Routines, as inside a Bot.
            DestinationRow(workspace: workspace, title: "Routines", symbol: "calendar.badge.clock", item: .tasks, shortcut: "⇧⌘1")
                #if os(macOS)
                // In both lists, near the top, so each list finds its scroll view here.
                .background(KeptListAnchor())
                #endif
            // Each Bot's run log (`docs/neo-tasks.md`), where Skills was.
            DestinationRow(workspace: workspace, title: "Tasks", symbol: "checklist", item: .feed)
                .accessibilityIdentifier("tasks.feed")
            // What the chats made, and search over it (`docs/neo-library.md`).
            DestinationRow(workspace: workspace, title: "Library", symbol: "books.vertical", item: .library)
                .accessibilityIdentifier("library.row")
            #if os(macOS)
            if workspace.roster != nil {
                boardRow("Board", slug: BoardAddress.defaultSlug)
                ForEach(standaloneBoards) { board in
                    boardRow(LocalizedStringKey(board.name ?? board.slug), slug: board.slug)
                }
            }
            #endif
        }
    }

    #if os(macOS)
    private func boardRow(_ title: LocalizedStringKey, slug: String) -> some View {
        DestinationRow(workspace: workspace, title: title, symbol: "rectangle.split.3x1",
                       item: .board(BoardAddress.projectless(slug)))
            .accessibilityIdentifier("board.row.\(slug)")
    }
    #endif

    /// The height these rows and the pills add to (or take from) upstream's rows and switcher above
    /// the list, so its states centre in the space below them (`SidebarView.navigationHeight`).
    static func extraHeight(isCompact: Bool, bots: Bool, botMode: Bool) -> CGFloat {
        let row = SidebarMetrics.rowHeight
        if isCompact {
            // Upstream: the Chats | Bots switch, then All Bots, Tasks and Skills, or Tasks and
            // Skills. Here: the Bots pills alone.
            return (bots ? 48 : 0) - CGFloat(bots ? 3 : 2) * row
        }
        // Needs You, Tasks and Library in place of Skills, and in Bots mode of All Bots.
        return (bots ? row : 2 * row) + (botMode ? row : 0)
    }
}

#if os(macOS)
extension Notification.Name {
    static let neoBoardEnabled = Notification.Name("neo.board.enabled")
}

extension BotWorkspace {
    func openNeoBoardFromMenu() {
        let target = NeoNavBoard.macCommand(
            selection: selection, currentProject: currentProjectID, lastUsed: NeoNavBoard.lastUsed(for: id),
            listed: { projects?.project($0) != nil }
        )
        sidebarMode = .chats
        pick(target)
    }
}
#endif

#if os(iOS)
struct NeoChatsFilterTitle: View {
    @Bindable var workspace: BotWorkspace
    let only: InboxFilter

    private var scope: InboxShow { workspace.inboxShow }

    private var activeFilter: String {
        if only == .all {
            return scope == .all ? String(localized: "All") : scope.title
        }
        return scope == .all ? only.title : String(localized: "\(scope.title), \(only.title)")
    }

    var body: some View {
        NeoFilterTitle(title: String(localized: "Chats"), active: scope == .all && only == .all ? nil : activeFilter,
                       label: String(localized: "Filter chats")) {
            Section("Show") {
                Picker("Show", selection: $workspace.inboxShow) {
                    ForEach(InboxShow.allCases, id: \.self) { show in
                        Text(show == .all ? String(localized: "All") : show.title).tag(show)
                    }
                }
                .pickerStyle(.inline)
                .labelsHidden()
            }
            Section("Only") {
                ForEach(NeoListPills.chatFilters, id: \.self) { filter in
                    Button {
                        workspace.inboxFilter = NeoListPills.toggled(only, tapping: filter)
                    } label: {
                        Label(filter.title, systemImage: only == filter ? "checkmark" : filter.symbol)
                    }
                    .accessibilityAddTraits(only == filter ? .isSelected : [])
                }
            }
            Section {
                Button("Mark All as Read", systemImage: "envelope.open") {
                    Task { await workspace.unread.markAllRead(workspace.unreadChatKeys) }
                }
                .disabled(workspace.unreadChatKeys.isEmpty)
            }
        }
    }
}

/// A screen's title that opens its filters (`docs/neo-interface.md`, Filters): the title alone, or
/// "Title · what's on", with a chevron. Chats, Bots, Tasks, Routines and Library use it on iPhone.
struct NeoFilterTitle<Content: View>: View {
    let title: String
    /// What the filters narrow to; nil when they show everything.
    var active: String?
    let label: String
    @ViewBuilder let content: () -> Content

    var body: some View {
        Menu(content: content) {
            HStack(spacing: 6) {
                Text(active.map { String(localized: "\(title) · \($0)") } ?? title)
                    .lineLimit(1)
                Image(systemName: "chevron.down")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Theme.secondaryText)
            }
            .foregroundStyle(Theme.primaryText)
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .menuIndicator(.hidden)
        .accessibilityLabel(label)
        .accessibilityValue(active ?? String(localized: "All"))
    }
}
#endif

/// The same filters where a screen has no title of its own to tap (iPad, Mac): a toolbar button,
/// filled while something is filtered out.
struct NeoFilterToolbarMenu<Content: View>: View {
    let isFiltered: Bool
    let label: String
    let identifier: String
    @ViewBuilder let content: () -> Content

    var body: some View {
        Menu(content: content) {
            Label(label, systemImage: isFiltered ? "line.3.horizontal.decrease.circle.fill" : "line.3.horizontal.decrease.circle")
        }
        .accessibilityValue(isFiltered ? String(localized: "Filtered") : String(localized: "All"))
        .accessibilityIdentifier(identifier)
    }
}

#if os(iOS)
/// The Bots list's title on iPhone: its Only filters, each with its count, and Mark All as Read.
struct NeoBotsFilterTitle: View {
    @Bindable var workspace: BotWorkspace

    var body: some View {
        let only = workspace.sidebarFilter
        NeoFilterTitle(title: String(localized: "Bots"), active: only == .all ? nil : only.title,
                       label: String(localized: "Filter Bots")) {
            Section("Only") {
                ForEach(NeoListPills.filters, id: \.self) { filter in
                    let count = workspace.sidebarCount(for: filter)
                    Button {
                        workspace.sidebarFilter = NeoListPills.toggled(only, tapping: filter)
                    } label: {
                        Label(count > 0 ? String(localized: "\(filter.title) · \(count)") : filter.title,
                              systemImage: only == filter ? "checkmark" : filter.symbol)
                    }
                    .accessibilityAddTraits(only == filter ? .isSelected : [])
                    .accessibilityIdentifier("inbox.filter.\(filter.rawValue)")
                }
            }
            Section {
                Button("Mark All as Read", systemImage: "envelope.open") {
                    Task { await workspace.unread.markAllRead(workspace.sidebarUnreadKeys) }
                }
                .disabled(workspace.sidebarUnreadKeys.isEmpty)
                .accessibilityIdentifier("inbox.filter.markRead")
            }
        }
    }
}

extension EnvironmentValues {
    @Entry var neoListScroll: NeoListScroll?
}

struct NeoListScroll {
    let setCollapsed: (Bool) -> Void
}

struct NeoListComposerScroll: ViewModifier {
    @Environment(\.neoListScroll) private var scroll
    @State private var reference: Double?

    func body(content: Content) -> some View {
        content
            .onScrollPhaseChange { oldPhase, phase, context in
                guard scroll != nil else { return }
                let position = max(0, NeoScrollSample(context.geometry).position)
                switch phase {
                case .tracking:
                    reference = position
                case .interacting:
                    if oldPhase != .tracking { reference = position }
                case .decelerating:
                    break
                default:
                    reference = nil
                }
            }
            .onScrollGeometryChange(for: NeoScrollSample.self, of: NeoScrollSample.init) { old, new in
                guard scroll != nil, reference != nil else { return }
                let position = max(0, new.position)
                // The header, keyboard and tabs can move the list without a change in scroll direction.
                if new.hasSameLayout(as: old) {
                    updateChrome(at: position)
                } else {
                    reference = position
                }
            }
    }

    private func updateChrome(at position: Double) {
        guard let reference else { return }
        let delta = position - reference
        guard abs(delta) > 16 || (position <= 1 && delta < 0) else { return }
        self.reference = position
        scroll?.setCollapsed(delta > 0)
    }
}

extension NeoScrollSample {
    nonisolated init(_ geometry: ScrollGeometry) {
        self.init(offset: Double(geometry.contentOffset.y), topInset: Double(geometry.contentInsets.top),
                  bottomInset: Double(geometry.contentInsets.bottom), viewportHeight: Double(geometry.containerSize.height))
    }
}
#endif
