#if os(iOS)
import Combine
import HermesKit
import SwiftUI

/// The places' names and symbols in the nav and its long-press row (`docs/neo-interface.md`,
/// Bottom navigation).
extension NeoNavDestination {
    var title: String {
        switch self {
        case .chats: String(localized: "Chats")
        case .bots: String(localized: "Bots")
        case .tasks: String(localized: "Tasks")
        case .routines: String(localized: "Routines")
        case .library: String(localized: "Library")
        case .board: String(localized: "Board")
        case .projects: String(localized: "Projects")
        case .skills: String(localized: "Skills")
        case .needsYou: String(localized: "Needs You")
        }
    }

    var symbol: String {
        switch self {
        case .chats: "bubble.left.and.bubble.right"
        case .bots: "face.smiling"
        case .tasks: "checklist"
        case .routines: "calendar.badge.clock"
        case .library: "books.vertical"
        case .board: "rectangle.split.3x1"
        case .projects: "folder"
        case .skills: "book.closed"
        case .needsYou: "hand.raised"
        }
    }
}

/// The pins, one set for the device (`NeoNavPinStore`): every window reads the same.
@Observable
final class NeoNavPinsModel {
    static let shared = NeoNavPinsModel()

    private(set) var pins: NeoNavPins

    private init() {
        pins = NeoNavPinStore.load(from: .standard)
        #if DEBUG
        // `-HERMES_NAV_PINS board,bots`: those places pinned, as if picked (screenshots).
        // `-HERMES_NAV_HINT YES|NO`: the one-time hold hint shown again, or put away.
        let flagged = pins
        if let names = UserDefaults.standard.string(forKey: "HERMES_NAV_PINS") {
            pins = NeoNavPins(hasSeenHoldHint: pins.hasSeenHoldHint)
            names.split(separator: ",").compactMap { NeoNavDestination(rawValue: String($0)) }.forEach { pins.pin($0) }
        }
        switch UserDefaults.standard.string(forKey: "HERMES_NAV_HINT") {
        case "YES": pins = NeoNavPins(picks: pins.picks)
        case "NO": pins.holdHintSeen()
        default: break
        }
        if pins != flagged { NeoNavPinStore.save(pins, to: .standard) }
        #endif
    }

    func pin(_ destination: NeoNavDestination) {
        pins.pin(destination)
        NeoNavPinStore.save(pins, to: .standard)
    }

    func holdHintSeen() {
        guard !pins.hasSeenHoldHint else { return }
        pins.holdHintSeen()
        NeoNavPinStore.save(pins, to: .standard)
    }
}

/// iPhone (any compact width): the four slots under the composer, the long-press row and the hint,
/// over the slots' stacks (`NeoNavStacksView`). Wider windows keep the sidebar and show none of it.
struct NeoNavShell: ViewModifier {
    let workspace: BotWorkspace
    let isCompact: Bool

    private struct ComposerQuery: Equatable {
        let isCompact: Bool
        let mode: SidebarMode
        let text: String
    }

    @Environment(AppModel.self) private var app
    @Environment(\.scenePhase) private var scenePhase
    @State private var keyboardIsUp = false
    @State private var holding: NeoNavSlot?
    @State private var stacks = NeoNavStacksModel()
    @State private var navCollapsed = false
    @Namespace private var activeNavIcon
    @State private var listQueries: [SidebarMode: String] = [:]
    @FocusState private var pillFocused: Bool
    @Environment(WindowRouter.self) private var router: WindowRouter?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var pinsModel: NeoNavPinsModel { .shared }
    private var botMode: Bool { workspace.roster != nil }

    private var showsComposer: Bool {
        !stacks.stacks.showsDetail && (!keyboardIsUp || pillFocused)
    }

    private var composerQuery: ComposerQuery {
        ComposerQuery(isCompact: isCompact, mode: workspace.sidebarMode, text: workspace.searchText)
    }

    func body(content: Content) -> some View {
        VStack(spacing: 0) {
            Group {
                // A compact window's slots each keep a stack of their own, in place of the
                // collapsed split view's one (`NeoNavStacksView`).
                if isCompact {
                    NeoNavStacksView(workspace: workspace, model: stacks) { listQueries[.chats] = "" }
                        .environment(\.neoListScroll, NeoListScroll(setCollapsed: updateListChrome))
                        // A tap anywhere above the pill puts its keyboard away. Alongside, not instead:
                        // the tap still opens the row or result it landed on.
                        .simultaneousGesture(TapGesture().onEnded { pillFocused = false }, isEnabled: pillFocused)
                } else {
                    content
                }
            }
                .overlay {
                    if holding != nil {
                        // Everything but the nav dims; a tap or a drag anywhere puts the row away.
                        Theme.scrim
                            .ignoresSafeArea(edges: .top)
                            .contentShape(Rectangle())
                            .onTapGesture { holding = nil }
                            .gesture(DragGesture(minimumDistance: 8).onEnded { _ in holding = nil })
                            .accessibilityHidden(true)
                            .transition(.opacity)
                    }
                }
                .animation(reduceMotion ? nil : Theme.snappy, value: holding)
            if isCompact {
                VStack(spacing: 0) {
                    if showsComposer {
                        HStack(spacing: 8) {
                            if navCollapsed { expandNavigation }
                            NeoSearchOrAskPill(workspace: workspace, focused: $pillFocused)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6)
                        .transition(.opacity)
                    }
                    if !keyboardIsUp && !navCollapsed {
                        NeoNavBar(workspace: workspace, pinsModel: pinsModel, stacks: stacks,
                                  activeNavIcon: activeNavIcon, holding: $holding)
                            .transition(reduceMotion ? .opacity : .identity)
                    }
                }
                .background(Theme.canvas.ignoresSafeArea(edges: .bottom))
                .animation(reduceMotion ? nil : Theme.snappy, value: keyboardIsUp)
                .animation(reduceMotion ? nil : Theme.snappy, value: showsComposer)
                .animation(reduceMotion ? .easeInOut(duration: 0.18) : Theme.snappy, value: navCollapsed)
                .zIndex(1)
            }
        }
        // The keyboard takes the nav's place: only the composer sits on it. A hardware keyboard's
        // shortcut bar is too short to count.
        .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillShowNotification)) { note in
            let frame = note.userInfo?[UIResponder.keyboardFrameEndUserInfoKey] as? CGRect ?? .zero
            keyboardIsUp = frame.height > 120
            holding = nil
        }
        .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillHideNotification)) { _ in
            keyboardIsUp = false
        }
        .onChange(of: stacks.stacks.showsDetail) { _, showsDetail in
            if showsDetail { navCollapsed = false }
        }
        .onChange(of: router?.sidebarSearchFocus) {
            guard isCompact, showsComposer else { return }
            pillFocused = true
        }
        // A Board pin opens the last board used on this gateway.
        .onChange(of: workspace.selection, initial: true) { _, selection in
            if case .board(let id) = selection { NeoNavBar.rememberBoard(id, gateway: workspace.id) }
        }
        .onChange(of: isCompact) {
            holding = nil
            navCollapsed = false
        }
        .onChange(of: composerQuery, initial: true, updateComposerQuery)
        // Needs You's badge counts every gateway's requests, as the hub does: read on appear and
        // every minute while the app is in front (the hub reads every 30 s while it's open).
        .task(id: isCompact && scenePhase == .active) {
            guard isCompact, scenePhase == .active else { return }
            while !Task.isCancelled {
                await app.refreshLedger()
                do { try await Task.sleep(for: .seconds(60)) } catch { return }
            }
        }
        #if DEBUG
        // `-HERMES_NAV_HOLD 1|2|3`: that slot's long-press row, once launch settles (screenshots).
        .task {
            guard let raw = LaunchFlags.take("HERMES_NAV_HOLD"), let number = Int(raw),
                  let slot = NeoNavSlot(rawValue: number) else { return }
            try? await Task.sleep(for: .seconds(3))
            if NeoNavPins.offersChoice(slot, botMode: botMode) { holding = slot }
        }
        #endif
    }

    private var expandNavigation: some View {
        let destination = pinsModel.pins.destination(for: stacks.stacks.current, botMode: botMode)
        return Button {
            updateListChrome(collapsed: false)
        } label: {
            NeoActiveNavIcon(destination: destination, badge: nil, namespace: activeNavIcon)
                .frame(width: 44, height: 44)
                .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .glassEffect(.regular, in: Circle())
        .accessibilityLabel(Text("\(destination.title), Show Navigation"))
        .accessibilityIdentifier("neoNav.expand")
        .transition(reduceMotion ? .opacity : .identity)
    }

    private func updateListChrome(collapsed: Bool) {
        guard stacks.stacks.current == .one, !stacks.stacks.showsDetail else { return }
        pillFocused = false
        holding = nil
        navCollapsed = collapsed
    }

    private func updateComposerQuery(from previous: ComposerQuery, to current: ComposerQuery) {
        guard current.isCompact else {
            listQueries.removeAll()
            return
        }
        if previous.isCompact, previous.mode != current.mode, let saved = listQueries[current.mode] {
            workspace.searchText = saved
            if current.mode == .chats {
                // The field can be unchanged when both sides had the same text.
                workspace.search.query = ""
                workspace.search.query = saved
            }
        } else {
            listQueries[current.mode] = current.text
        }
    }
}

/// The four slots. A tap opens the slot's pinned place; a long-press shows the slot's places in a
/// row just above, where a tap opens one and pins it. The lit slot is the one in front.
struct NeoNavBar: View {
    let workspace: BotWorkspace
    let pinsModel: NeoNavPinsModel
    let stacks: NeoNavStacksModel
    let activeNavIcon: Namespace.ID
    @Binding var holding: NeoNavSlot?

    @Environment(AppModel.self) private var app
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Namespace private var lit
    /// A long-press opened the row: the tap its release also sends is swallowed.
    @State private var swallowsTap = false
    @State private var showsHint = false
    @State private var barWidth: CGFloat = 0
    @State private var stripWidth: CGFloat = 0
    @AccessibilityFocusState private var stripFocus: NeoNavDestination?

    private var botMode: Bool { workspace.roster != nil }
    private var pins: NeoNavPins { pinsModel.pins }

    /// The slot in front, whose stack is on show.
    private var litSlot: NeoNavSlot { stacks.stacks.current }

    var body: some View {
        VStack(spacing: 2) {
            if showsHint, holding == nil {
                hint
                    .padding(.horizontal, 16)
                    .padding(.top, 6)
                    .transition(.opacity)
            }
            slots
        }
        .dynamicTypeSize(...DynamicTypeSize.xxxLarge)
        .background(Theme.canvas.ignoresSafeArea(edges: .bottom))
        .sensoryFeedback(.selection, trigger: litSlot)
        .sensoryFeedback(trigger: holding) { _, new in new == nil ? nil : .impact(weight: .medium) }
        .animation(reduceMotion ? nil : Theme.snappy, value: litSlot)
        .animation(reduceMotion ? nil : Theme.snappy, value: holding)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.2), value: showsHint)
        .onChange(of: holding) { _, slot in
            if let slot {
                pinsModel.holdHintSeen()
                showsHint = false
                stripFocus = pins.destination(for: slot, botMode: botMode)
            } else {
                // The release sent no tap after all: the next one is the person's.
                swallowsTap = false
            }
        }
        .task {
            // The hint waits for the first screen to settle.
            guard pins.showsHoldHint(botMode: botMode) else { return }
            try? await Task.sleep(for: .seconds(1.5))
            guard pins.showsHoldHint(botMode: botMode) else { return }
            // Shown once: it stays until tapped or the nav goes, and never comes back.
            showsHint = true
            pinsModel.holdHintSeen()
        }
    }

    // MARK: Slots

    private var slots: some View {
        HStack(spacing: 0) {
            ForEach(NeoNavSlot.allCases, id: \.self) { slot in
                slotButton(slot)
            }
        }
        .padding(.horizontal, 12)
        .padding(.top, 4)
        .padding(.bottom, 2)
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { barWidth = $0 }
        .overlay(alignment: .topLeading) {
            if let holding {
                strip(for: holding)
                    .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { stripWidth = $0 }
                    .offset(x: stripX(for: holding), y: -stripHeightAbove)
                    .transition(reduceMotion ? .opacity : .scale(scale: 0.92, anchor: .bottom).combined(with: .opacity))
            }
        }
    }

    private func slotButton(_ slot: NeoNavSlot) -> some View {
        let destination = pins.destination(for: slot, botMode: botMode)
        let isLit = litSlot == slot
        let choice = NeoNavPins.offersChoice(slot, botMode: botMode)
        return Button {
            if swallowsTap {
                swallowsTap = false
                return
            }
            tap(slot)
        } label: {
            Group {
                if isLit {
                    NeoActiveNavIcon(destination: destination, badge: badge(for: destination), namespace: activeNavIcon)
                } else {
                    NeoNavIcon(destination: destination, badge: badge(for: destination))
                }
            }
                .frame(maxWidth: .infinity, minHeight: 44)
                .background {
                    if isLit {
                        Capsule()
                            .fill(Theme.controlFill)
                            .overlay(Capsule().strokeBorder(Theme.hairline, lineWidth: 0.5))
                            .frame(width: 64, height: 40)
                            .matchedGeometryEffect(id: "lit", in: lit)
                    }
                }
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .simultaneousGesture(LongPressGesture(minimumDuration: 0.4).onEnded { _ in
            guard choice else { return }
            swallowsTap = true
            holding = slot
        }, isEnabled: choice)
        .accessibilityLabel(label(for: destination))
        .accessibilityAddTraits(isLit ? .isSelected : [])
        .accessibilityIdentifier("neoNav.slot\(slot.rawValue)")
        .accessibilityShowsLargeContentViewer {
            Label(destination.title, systemImage: destination.symbol)
        }
        .modifier(ShowOptionsAction(isEnabled: choice) { holding = slot })
    }

    /// Each slot keeps its stack (`NeoNavStacks`): a tap on another slot brings it back as it was
    /// left, its pinned place when it was at its root; a tap on the lit slot goes back to its root
    /// (scrolling the root to the top is for later).
    private func tap(_ slot: NeoNavSlot) {
        holding = nil
        switch stacks.stacks.tap(slot) {
        case .toRoot:
            popToRoot(slot)
        case .restore(let page):
            // A chat Library opened comes back over Library, not in Chats.
            stacks.stacks.expectChat(over: page.over)
            workspace.pick(page.restoredSelection)
        case .openRoot:
            openRoot(slot)
        }
    }

    /// A place picked in the long-press row: pinned, then its slot opens on it, at its root.
    private func open(_ destination: NeoNavDestination) {
        let slot = destination.slot
        if slot == .one {
            // The list comes back, then turns to the pinned side (`NeoNavStacksView` keeps the
            // two together): turned first, the chat leaving would show the other side's.
            if stacks.stacks.current == .one { popToRoot(.one, animated: false) } else { stacks.stacks.showList() }
            workspace.sidebarMode = destination == .bots ? .bots : .chats
            return
        }
        let before = stacks.root(slot, in: workspace)
        if stacks.stacks.current == slot, stacks.reopenRoot(slot, in: workspace) == before {
            popToRoot(slot, animated: !reduceMotion)
        } else {
            openRoot(slot)
        }
    }

    private func openRoot(_ slot: NeoNavSlot) {
        guard slot != .one else {
            stacks.stacks.showList()
            return
        }
        workspace.pick(stacks.reopenRoot(slot, in: workspace))
    }

    /// Every page over the slot's root goes, the selection's and the screens' own, as the back
    /// button's menu would take them.
    private func popToRoot(_ slot: NeoNavSlot, animated: Bool = true) {
        guard !stacks.popToRoot(slot, animated: animated && !reduceMotion), stacks.stacks.page != nil else { return }
        if slot == .one { stacks.stacks.showList() } else { openRoot(slot) }
    }

    // MARK: Badges

    private func badge(for destination: NeoNavDestination) -> NeoNavIcon.Badge? {
        switch destination {
        case .chats, .bots:
            let count = workspace.unread.unreadCount(inBots: destination == .bots)
            return count > 0 ? .count(count, attention: false) : nil
        case .needsYou:
            let count = NeedsYouHub.waitingCount(app: app)
            return count > 0 ? .count(count, attention: true) : nil
        case .tasks:
            return tasksAtWork ? .dot : nil
        case .routines, .library, .board, .projects, .skills:
            return nil
        }
    }

    /// A Bot's own work is live: a routine's run, a card's worker or a helper, by the allowlist
    /// Tasks keeps (`TaskFeedSource`). A chat at work, a Bot Chat included, leaves the dot off. A
    /// session's source comes from the chat list, else from what Tasks last read.
    private var tasksAtWork: Bool {
        let live = workspace.activity.lines.filter(\.value.isLive).keys
        guard !live.isEmpty else { return false }
        let feed = app.neo.taskFeeds[workspace.id]
        return TaskFeedSource.dotLights(liveKeys: live) { key in
            if let session = workspace.session(forKey: key) { return session.source }
            return feed?.sessions.values.lazy.flatMap { $0 }.first { $0.id == key || $0.stableID == key }?.source
        }
    }

    private func label(for destination: NeoNavDestination) -> String {
        switch badge(for: destination) {
        case .count(let count, attention: true)?: String(localized: "\(destination.title), \(count) waiting")
        case .count(let count, attention: false)?: String(localized: "\(destination.title), \(count) unread")
        case .dot?: String(localized: "\(destination.title), working")
        case nil: destination.title
        }
    }

    // MARK: Long-press row

    /// How far above the bar's top the row's top sits: its height and the gap with the tip.
    private var stripHeightAbove: CGFloat { 96 }

    /// The row starts over its slot, kept inside the bar's edges.
    private func stripX(for slot: NeoNavSlot) -> CGFloat {
        let slotWidth = (barWidth - 24) / CGFloat(NeoNavSlot.allCases.count)
        let centre = 12 + slotWidth * (CGFloat(slot.rawValue) - 0.5)
        return min(max(centre - stripWidth / 2, 10), max(10, barWidth - stripWidth - 10))
    }

    private func strip(for slot: NeoNavSlot) -> some View {
        let pinned = pins.destination(for: slot, botMode: botMode)
        return HStack(spacing: 6) {
            ForEach(NeoNavPins.options(for: slot, botMode: botMode), id: \.self) { option in
                Button {
                    pinsModel.pin(option)
                    holding = nil
                    open(option)
                } label: {
                    NeoNavOption(destination: option, isPinned: option == pinned,
                                 badge: option == pinned ? nil : badge(for: option))
                }
                .buttonStyle(.plain)
                .accessibilityLabel(option.title)
                .accessibilityValue(option == pinned ? String(localized: "pinned") : "")
                .accessibilityHint(option == pinned ? "" : String(localized: "Opens it and pins it to this place in the bar."))
                .accessibilityFocused($stripFocus, equals: option)
                .accessibilityIdentifier("neoNav.option.\(option.rawValue)")
            }
        }
        .padding(6)
        .background {
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .fill(Theme.surfaceRaised)
                .shadow(color: Theme.shadow, radius: 14, y: 6)
        }
        .overlay(alignment: .bottomLeading) {
            // The tip points at the slot that was held.
            Rectangle()
                .fill(Theme.surfaceRaised)
                .frame(width: 12, height: 12)
                .rotationEffect(.degrees(45))
                .offset(x: tipX(for: slot) - 6, y: 6)
                .accessibilityHidden(true)
        }
        .accessibilityElement(children: .contain)
        .accessibilityAddTraits(.isModal)
        .accessibilityAction(.escape) { holding = nil }
        .accessibilityIdentifier("neoNav.strip")
    }

    private func tipX(for slot: NeoNavSlot) -> CGFloat {
        let slotWidth = (barWidth - 24) / CGFloat(NeoNavSlot.allCases.count)
        let centre = 12 + slotWidth * (CGFloat(slot.rawValue) - 0.5)
        return min(max(centre - stripX(for: slot), 22), max(22, stripWidth - 22))
    }

    private var hint: some View {
        Button {
            pinsModel.holdHintSeen()
            showsHint = false
        } label: {
            Text("Touch and hold an icon to choose what it opens.")
                .font(.footnote)
                .foregroundStyle(Theme.inkForeground)
                .multilineTextAlignment(.center)
                .padding(.horizontal, 14)
                .padding(.vertical, 9)
                .background(Capsule().fill(Theme.ink))
        }
        .buttonStyle(.plain)
        .accessibilityHint(String(localized: "Dismisses this tip."))
        .accessibilityIdentifier("neoNav.hint")
    }

    // MARK: Last board

    static func boardKey(_ gateway: UUID) -> String { "neo.nav.lastBoard.\(gateway.uuidString)" }

    static func rememberBoard(_ projectID: String, gateway: UUID) {
        UserDefaults.standard.set(projectID, forKey: boardKey(gateway))
    }
}

/// VoiceOver's way to the long-press row: an action on each slot that has one.
private struct ShowOptionsAction: ViewModifier {
    let isEnabled: Bool
    let action: () -> Void

    func body(content: Content) -> some View {
        if isEnabled {
            content.accessibilityAction(named: Text("Show options"), action)
        } else {
            content
        }
    }
}

private struct NeoActiveNavIcon: View {
    let destination: NeoNavDestination
    let badge: NeoNavIcon.Badge?
    let namespace: Namespace.ID

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        if reduceMotion {
            NeoNavIcon(destination: destination, badge: badge)
                .transition(.opacity)
        } else {
            NeoNavIcon(destination: destination, badge: badge)
                .matchedGeometryEffect(id: "activeNavIcon", in: namespace, properties: .position)
        }
    }
}

/// A slot's icon with its badge: a count (orange for Needs You), or a dot while Bots work.
struct NeoNavIcon: View {
    enum Badge: Equatable {
        case count(Int, attention: Bool)
        case dot
    }

    let destination: NeoNavDestination
    let badge: Badge?

    var body: some View {
        Image(systemName: destination.symbol)
            .font(.system(size: 20, weight: .regular))
            .foregroundStyle(Theme.primaryText)
            .frame(width: 30, height: 28)
            .overlay(alignment: .topTrailing) {
                switch badge {
                case .count(let count, let attention)?:
                    Text(count > 9 ? "9+" : "\(count)")
                        .font(.caption2.weight(.bold).monospacedDigit())
                        .foregroundStyle(attention ? Color.white : Theme.inkForeground)
                        .padding(.horizontal, 4)
                        .frame(minWidth: 17, minHeight: 17)
                        .background(Capsule().fill(attention ? Theme.warning : Theme.ink))
                        .overlay(Capsule().strokeBorder(Theme.canvas, lineWidth: 1.5))
                        .offset(x: 9, y: -6)
                case .dot?:
                    Circle()
                        .fill(Theme.success)
                        .frame(width: 8, height: 8)
                        .overlay(Circle().strokeBorder(Theme.canvas, lineWidth: 1.5))
                        .offset(x: 3, y: -1)
                case nil:
                    EmptyView()
                }
            }
            .accessibilityHidden(true)
    }
}

/// One place in the long-press row: a real button with its icon and a short name, filled when it
/// is the slot's pin.
private struct NeoNavOption: View {
    let destination: NeoNavDestination
    let isPinned: Bool
    let badge: NeoNavIcon.Badge?

    var body: some View {
        VStack(spacing: 5) {
            Image(systemName: destination.symbol)
                .font(.system(size: 19))
                .frame(height: 24)
                .overlay(alignment: .topTrailing) {
                    if case .count(let count, _)? = badge {
                        Text(count > 9 ? "9+" : "\(count)")
                            .font(.caption2.weight(.bold).monospacedDigit())
                            .foregroundStyle(Theme.inkForeground)
                            .padding(.horizontal, 4)
                            .frame(minWidth: 16, minHeight: 16)
                            .background(Capsule().fill(Theme.ink))
                            .offset(x: 10, y: -6)
                    }
                }
            Text(destination.title)
                .font(.caption.weight(.semibold))
                .lineLimit(1)
        }
        .foregroundStyle(isPinned ? Theme.inkForeground : Theme.primaryText)
        .frame(minWidth: 72, minHeight: 62)
        .padding(.horizontal, 4)
        .background {
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(isPinned ? Theme.ink : Theme.controlFill)
        }
        .contentShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
    }
}

/// The list's "Search or ask" composer, where the bottom bar's search and New Chat
/// were. What's typed searches as it changes: the list shows its search results, with their
/// filters, and comes back when the text is cleared. Send starts a new chat with the text, which
/// opens over the list in slot 1. Empty, its button starts Talk in a new chat. The results are
/// Library's (`LibraryHandOffResults`): a tap on one moves the search to Library in slot 3 and
/// opens it there (`docs/neo-library.md` §3).
/// On Bots, the text filters the roster and Send or Talk opens the default profile's Bot Chat.
struct NeoSearchOrAskPill: View {
    @Bindable var workspace: BotWorkspace
    var focused: FocusState<Bool>.Binding

    private var searchesBots: Bool { workspace.filtersBots }
    private var defaultBot: BotProfile? { workspace.roster?.profiles.first(where: \.isDefault) }
    private var hasText: Bool { NeoSearchOrAsk.message(workspace.searchText) != nil }
    private var prompt: LocalizedStringKey {
        if searchesBots, let defaultBot { return "Search or ask \(defaultBot.title)" }
        return "Search or ask Hermes"
    }

    var body: some View {
        HStack(spacing: 4) {
            if let roster = workspace.roster { creationMenu(roster) }
            TextField(prompt, text: $workspace.searchText)
                .focused(focused)
                .submitLabel(.send)
                .onSubmit(send)
                .padding(.leading, workspace.roster == nil ? 18 : 0)
                .frame(minHeight: 44)
                .accessibilityIdentifier("neoNav.searchOrAsk")
                .accessibilityHint(searchesBots
                    ? String(localized: "Filters Bots and group chats as you type. Send asks the default Bot.")
                    : String(localized: "Searches your chats and Library as you type. Send asks Hermes in a new chat."))
            if !workspace.searchText.isEmpty {
                Button {
                    workspace.searchText = ""
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .font(.body)
                        .foregroundStyle(Theme.tertiaryText)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(String(localized: "Clear search"))
                .accessibilityIdentifier("neoNav.searchOrAsk.clear")
            }
            if focused.wrappedValue {
                Button {
                    focused.wrappedValue = false
                } label: {
                    Image(systemName: "keyboard.chevron.compact.down")
                        .font(.body)
                        .foregroundStyle(Theme.secondaryText)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(String(localized: "Hide Keyboard"))
                .accessibilityIdentifier("neoNav.searchOrAsk.hideKeyboard")
            }
            sendOrTalk
        }
        .glassEffect(.regular, in: Capsule())
    }

    private func creationMenu(_ roster: BotRoster) -> some View {
        Menu {
            Button("New Bot", systemImage: "plus") { roster.isCreatingBot = true }
                .disabled(!roster.isConnected)
            if roster.groupRooms.isAvailable {
                Button("New Group Chat", systemImage: "person.3") { roster.isCreatingGroup = true }
                    .disabled(!roster.isConnected || roster.visibleBots.count < 2)
            }
        } label: {
            Image(systemName: "plus")
                .font(.system(size: 16, weight: .semibold))
                .foregroundStyle(Theme.secondaryText)
                .frame(width: 44, height: 44)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(String(localized: "New"))
        .accessibilityIdentifier("neoNav.composer.new")
    }

    private var sendOrTalk: some View {
        Button {
            if hasText { send() } else { talk() }
        } label: {
            Image(systemName: hasText ? "arrow.up" : "waveform")
                .font(.system(size: 16, weight: .semibold))
                .foregroundStyle(Theme.inkForeground)
                .frame(width: 36, height: 36)
                .background(Circle().fill(Theme.ink))
                .frame(width: 44, height: 44)
                .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .disabled(searchesBots && defaultBot == nil)
        .accessibilityLabel(hasText ? String(localized: "Send") : String(localized: "Talk"))
        .accessibilityHint(searchesBots
            ? (hasText ? String(localized: "Sends this message to the default Bot.") : String(localized: "Starts Talk with the default Bot."))
            : (hasText ? String(localized: "Starts a new chat with this message.") : String(localized: "Starts a new chat and talks in it.")))
        .padding(.trailing, 4)
    }

    private func send() {
        guard let message = NeoSearchOrAsk.message(workspace.searchText) else { return }
        if searchesBots {
            guard let roster = workspace.roster, let defaultBot else { return }
            workspace.searchText = ""
            focused.wrappedValue = false
            workspace.pick(.bot(defaultBot.name))
            roster.conversation(for: defaultBot.name).sendComposerText(message)
            return
        }
        workspace.searchText = ""
        focused.wrappedValue = false
        workspace.startNewChat()
        workspace.draft.draft = message
        workspace.draft.send()
    }

    private func talk() {
        focused.wrappedValue = false
        if searchesBots {
            guard let defaultBot else { return }
            workspace.pick(.bot(defaultBot.name))
        } else {
            workspace.startNewChat()
        }
        workspace.voiceModeRequested = true
    }
}
#endif
