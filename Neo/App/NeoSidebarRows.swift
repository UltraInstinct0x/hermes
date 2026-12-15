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

    private var only: InboxFilter { workspace.inboxFilter }
    private var scope: InboxShow { workspace.inboxShow }

    private var activeFilter: String {
        if only == .all {
            return scope == .all ? String(localized: "All") : scope.title
        }
        return scope == .all ? only.title : String(localized: "\(scope.title), \(only.title)")
    }

    var body: some View {
        Menu {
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
        } label: {
            HStack(spacing: 6) {
                (scope == .all && only == .all ? Text("Chats") : Text("Chats · \(activeFilter)"))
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
        .accessibilityLabel("Filter chats")
        .accessibilityValue(activeFilter)
    }
}

/// The Bots list's Only filters and Mark All as Read.
struct NeoListPillsRow: View {
    @Bindable var workspace: BotWorkspace

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        ScrollView(.horizontal) {
            HStack(spacing: 8) {
                ForEach(NeoListPills.filters, id: \.self) { filter in
                    filterPill(filter)
                }
                markAllRead
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 6)
        }
        .scrollIndicators(.hidden)
        .scrollClipDisabled()
        .listRowInsets(EdgeInsets())
        .listRowSeparator(.hidden)
        .listRowBackground(Color.clear)
        .animation(reduceMotion ? nil : Theme.snappy, value: workspace.sidebarFilter)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(String(localized: "Filters"))
        .accessibilityIdentifier("inbox.pills")
    }

    private func filterPill(_ filter: InboxFilter) -> some View {
        let isOn = workspace.sidebarFilter == filter
        let count = workspace.sidebarCount(for: filter)
        return Button {
            workspace.sidebarFilter = NeoListPills.toggled(workspace.sidebarFilter, tapping: filter)
        } label: {
            NeoPill(isOn: isOn) {
                Text(filter.title)
                if count > 0 {
                    Text("\(count)")
                        .monospacedDigit()
                        .foregroundStyle(isOn ? Theme.inkForeground.opacity(0.75) : Theme.secondaryText)
                }
            }
        }
        .buttonStyle(.plain)
        .accessibilityLabel(filter.title)
        .accessibilityValue(count > 0 ? String(localized: "\(count)") : "")
        .accessibilityAddTraits(isOn ? .isSelected : [])
        .accessibilityHint(isOn ? String(localized: "Shows everything again.") : String(localized: "Shows only these."))
        .accessibilityIdentifier("inbox.pills.\(filter.rawValue)")
    }

    private var markAllRead: some View {
        Button {
            markAllAsRead()
        } label: {
            NeoPill(isOn: false) {
                Image(systemName: "envelope.open")
                    .accessibilityHidden(true)
            }
        }
        .buttonStyle(.plain)
        .disabled(workspace.sidebarUnreadKeys.isEmpty)
        .accessibilityLabel(String(localized: "Mark All as Read"))
        .accessibilityIdentifier("inbox.pills.markRead")
    }

    private func markAllAsRead() {
        Task { await workspace.unread.markAllRead(workspace.sidebarUnreadKeys) }
    }
}

/// One pill: filled with ink when on, a quiet fill otherwise.
private struct NeoPill<Label: View>: View {
    let isOn: Bool
    @ViewBuilder let label: Label

    @Environment(\.colorSchemeContrast) private var contrast

    var body: some View {
        HStack(spacing: 5) {
            label
        }
        .font(.subheadline.weight(.medium))
        .lineLimit(1)
        .foregroundStyle(isOn ? Theme.inkForeground : Theme.primaryText)
        .padding(.horizontal, 14)
        .frame(minHeight: 36)
        .background(Capsule().fill(isOn ? Theme.ink : Theme.controlFill))
        .overlay {
            if contrast == .increased, !isOn {
                Capsule().strokeBorder(Theme.hairline, lineWidth: 1)
            }
        }
        .contentShape(Capsule())
        .frame(minHeight: 44)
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
