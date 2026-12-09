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
/// over the split view's collapsed stack. Wider windows keep the sidebar and show none of it.
struct NeoNavShell: ViewModifier {
    let workspace: BotWorkspace
    let isCompact: Bool

    @Environment(AppModel.self) private var app
    @Environment(\.scenePhase) private var scenePhase
    @State private var keyboardIsUp = false
    @State private var holding: NeoNavSlot?
    @FocusState private var pillFocused: Bool
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var pinsModel: NeoNavPinsModel { .shared }
    private var botMode: Bool { workspace.roster != nil }

    private var showsPill: Bool {
        !workspace.navigation.showsDetail && workspace.sidebarMode == .chats && (!keyboardIsUp || pillFocused)
    }

    func body(content: Content) -> some View {
        // Below the split view, not in its safe area: the collapsed stack's own bottom bar (filter,
        // search, New) ignores a SwiftUI inset and would sit behind the nav.
        VStack(spacing: 0) {
            content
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
                    if showsPill {
                        NeoNewChatPill(workspace: workspace, focused: $pillFocused)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 6)
                            .transition(.opacity)
                    }
                    if !keyboardIsUp {
                        NeoNavBar(workspace: workspace, pinsModel: pinsModel, holding: $holding)
                            .transition(.move(edge: .bottom).combined(with: .opacity))
                    }
                }
                .background(Theme.canvas.ignoresSafeArea(edges: .bottom))
                .animation(reduceMotion ? nil : Theme.snappy, value: keyboardIsUp)
                .animation(reduceMotion ? nil : Theme.snappy, value: showsPill)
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
        // A Board pin opens the last board used on this gateway.
        .onChange(of: workspace.selection, initial: true) { _, selection in
            if case .board(let id) = selection { NeoNavBar.rememberBoard(id, gateway: workspace.id) }
        }
        .onChange(of: isCompact) { holding = nil }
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
}

/// The four slots. A tap opens the slot's pinned place; a long-press shows the slot's places in a
/// row just above, where a tap opens one and pins it. The lit slot follows the screen on show.
struct NeoNavBar: View {
    let workspace: BotWorkspace
    let pinsModel: NeoNavPinsModel
    @Binding var holding: NeoNavSlot?

    @Environment(AppModel.self) private var app
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Namespace private var lit
    /// A long-press opened the row: the tap its release also sends is swallowed.
    @State private var swallowsTap = false
    @State private var showsHint = false
    @State private var barWidth: CGFloat = 0
    @State private var stripWidth: CGFloat = 0
    /// The window the nav is in, whose stack a place's opening resets.
    @State private var window: UIWindow?
    @AccessibilityFocusState private var stripFocus: NeoNavDestination?

    private var botMode: Bool { workspace.roster != nil }
    private var pins: NeoNavPins { pinsModel.pins }

    private var litSlot: NeoNavSlot {
        NeoNavPlace.slot(selection: workspace.selection, showsDetail: workspace.navigation.showsDetail,
                         parentProject: workspace.navigation.parentProject)
    }

    private var here: NeoNavDestination? {
        NeoNavPlace.destination(selection: workspace.selection, mode: workspace.sidebarMode,
                                showsDetail: workspace.navigation.showsDetail)
    }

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
        .background(NeoNavStack.WindowProbe(window: $window).accessibilityHidden(true))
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
            NeoNavIcon(destination: destination, badge: badge(for: destination))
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

    /// The place pinned to the slot, unless its own screen is already on show (scrolling it to the
    /// top is for later).
    private func tap(_ slot: NeoNavSlot) {
        holding = nil
        let target = pins.destination(for: slot, botMode: botMode)
        // On its own place the tap does nothing; on a page pushed over it, it goes back to the place.
        // A Board can sit over its project's home, so a Board under a card is left as it is.
        if here == target, target == .board || !(window.map { NeoNavStack.isNested(in: $0) } ?? false) { return }
        open(target)
    }

    private func open(_ destination: NeoNavDestination) {
        // A new place replaces the screen pushed over the list, but not the pages a screen pushed
        // in its own stack (a Board over its project, a run's detail, Routines over Tasks): those
        // stay on top, even once the screen under them has gone. So when there are some, they go
        // first (`NeoNavUnwind`: Tasks' and Routines' through their own state, so a run opened
        // next isn't pushed over a stale one), and the place replaces the screen under them
        // without a slide.
        guard workspace.navigation.showsDetail, let window, NeoNavStack.isNested(in: window) else {
            go(to: destination)
            return
        }
        NeoNavUnwind.open { go(to: destination) }
    }

    private func go(to destination: NeoNavDestination) {
        switch destination {
        case .chats, .bots:
            // The list comes back (`showChatList` is the one way back to it), on the pinned side:
            // the list's own switch can have left it on the other.
            workspace.showChatList()
            workspace.sidebarMode = destination == .bots ? .bots : .chats
        case .tasks: workspace.pick(.feed)
        case .routines: workspace.pick(.tasks)
        case .projects: workspace.pick(.allProjects)
        case .skills: workspace.pick(.skills)
        case .needsYou: workspace.pick(.needsYou)
        case .board:
            let last = UserDefaults.standard.string(forKey: Self.boardKey(workspace.id))
            if let id = NeoNavBoard.project(lastUsed: last, listed: { workspace.projects?.project($0) != nil }) {
                workspace.pick(.board(id))
            } else {
                workspace.pick(.allProjects)
            }
        }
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
            return workspace.activity.lines.isEmpty ? nil : .dot
        case .routines, .board, .projects, .skills:
            return nil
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
                    if here != option { open(option) }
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

/// The collapsed split view's one navigation stack, in UIKit's hands: SwiftUI follows a pop there
/// as it follows the back button's menu, closing every page pushed on the way.
enum NeoNavStack {
    /// Whether a page is pushed over the screen the list opened.
    static func isNested(in window: UIWindow) -> Bool {
        (stack(in: window)?.viewControllers.count ?? 0) > 2
    }

    /// Pops the pages pushed over the screen the list opened, back to that screen, which a place
    /// then replaces as the sidebar's rows replace it. Returns whether there were any.
    static func popToScreen(in window: UIWindow) -> Bool {
        guard let stack = stack(in: window), stack.viewControllers.count > 2 else { return false }
        stack.popToViewController(stack.viewControllers[1], animated: false)
        return true
    }

    /// A push or pop is under way: the stack already lists where it goes, but SwiftUI hasn't caught up.
    static func isMoving(in window: UIWindow) -> Bool {
        stack(in: window)?.transitionCoordinator != nil
    }

    private static func stack(in window: UIWindow) -> UINavigationController? {
        splitView(in: window.rootViewController)?.viewControllers.first as? UINavigationController
    }

    private static func splitView(in controller: UIViewController?) -> UISplitViewController? {
        guard let controller else { return nil }
        if let split = controller as? UISplitViewController { return split }
        for child in controller.children {
            if let split = splitView(in: child) { return split }
        }
        return nil
    }

    /// Hands the view's window to SwiftUI once it has one.
    struct WindowProbe: UIViewRepresentable {
        @Binding var window: UIWindow?

        func makeUIView(context: Context) -> ProbeView {
            let view = ProbeView()
            view.isUserInteractionEnabled = false
            view.onWindow = { window = $0 }
            return view
        }

        func updateUIView(_ uiView: ProbeView, context: Context) {}

        final class ProbeView: UIView {
            var onWindow: ((UIWindow?) -> Void)?

            override func didMoveToWindow() {
                super.didMoveToWindow()
                // After this pass: a state change while SwiftUI updates is dropped.
                Task { @MainActor [weak self] in self?.onWindow?(self?.window) }
            }
        }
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

/// The Chats list's composer: what's typed starts a new chat, which opens; empty, its button
/// starts Talk in a new chat. It stands where the bottom bar's New Chat was.
struct NeoNewChatPill: View {
    let workspace: BotWorkspace
    var focused: FocusState<Bool>.Binding

    @State private var text = ""

    private var hasText: Bool { !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }

    var body: some View {
        HStack(spacing: 8) {
            TextField("Ask Hermes anything", text: $text)
                .focused(focused)
                .submitLabel(.send)
                .onSubmit { send() }
                .padding(.leading, 18)
                .frame(minHeight: 44)
                .accessibilityIdentifier("neoNav.newChat")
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
            .accessibilityLabel(hasText ? String(localized: "Send") : String(localized: "Talk"))
            .accessibilityHint(hasText ? String(localized: "Starts a new chat with this message.") : String(localized: "Starts a new chat and talks in it."))
            .padding(.trailing, 4)
        }
        .glassEffect(.regular, in: Capsule())
    }

    private func send() {
        let message = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !message.isEmpty else { return }
        text = ""
        focused.wrappedValue = false
        workspace.startNewChat()
        workspace.draft.draft = message
        workspace.draft.send()
    }

    private func talk() {
        focused.wrappedValue = false
        workspace.startNewChat()
        workspace.voiceModeRequested = true
    }
}

/// Places the nav opens stand on their own: no Back to the chat list, which is slot 1's.
struct NeoNavRootBack: ViewModifier {
    let workspace: BotWorkspace
    let isCompact: Bool

    private var isSlotRoot: Bool {
        switch workspace.selection {
        case .feed, .tasks, .allProjects, .skills, .needsYou: true
        default: false
        }
    }

    func body(content: Content) -> some View {
        content.navigationBarBackButtonHidden(isCompact && isSlotRoot)
    }
}
#endif
