import Foundation

public enum NeoNavPresentation: Equatable, Sendable {
    case expanded, collapsed, hidden

    public init(isCollapsed: Bool, keyboardIsUp: Bool) {
        self = keyboardIsUp ? .hidden : (isCollapsed ? .collapsed : .expanded)
    }

    public func showsComposerBackdrop(increaseContrast: Bool) -> Bool {
        self != .collapsed || increaseContrast
    }
}

/// Each slot's own navigation stack on iPhone (`docs/neo-interface.md`, Bottom navigation). A slot
/// stands on its root: slot 1 the list on its pinned side, the others their pinned place. A screen
/// the selection asks for shows in the slot that owns it (`NeoNavPlace.slot`), pushed over that
/// slot's root unless it is the root, so Back and the edge swipe only ever leave pages inside one
/// place, and do nothing at its root.
///
/// The window's selection stays the one source of what is on show, so only the slot in front has
/// a page the selection drives. Another slot's page is set aside when the person leaves it and
/// comes back with a tap on that slot. Pages a screen pushes of its own (a run's detail, Routines
/// over Tasks, Past runs) stay in their slot's stack as they are.
public struct NeoNavStacks: Equatable, Sendable {
    /// A screen the selection put over a slot's root.
    public struct Page: Equatable, Sendable {
        /// `nil`: the new-chat draft (or, in Bots mode, All Bots).
        public var selection: SidebarItem?
        /// The project home a chat was opened from (`CompactNavigation.parentProject`).
        public var parentProject: String?
        /// The slot it was opened over when that isn't the slot that owns it: a chat Library
        /// opened stays over Library (`docs/neo-library.md` §3), so Back leads there.
        public var over: NeoNavSlot?

        public init(selection: SidebarItem?, parentProject: String? = nil, over: NeoNavSlot? = nil) {
            self.selection = selection
            self.parentProject = parentProject
            self.over = over
        }

        /// What brings the page back. A chat that was open over its project comes back as the
        /// project: a chat picked again opens from the list, in slot 1.
        public var restoredSelection: SidebarItem? {
            switch selection {
            case nil, .session, .bot, .botChat: parentProject.map(SidebarItem.project) ?? selection
            default: selection
            }
        }

        public var showsGlobalComposer: Bool {
            switch selection {
            case .board, .skills, .feed, .project: true
            default: false
            }
        }
    }

    /// The slot in front, whose icon is lit.
    public private(set) var current: NeoNavSlot = .one
    /// The page over the front slot's root, if any.
    public private(set) var page: Page?
    /// The page each slot showed when the person left it.
    public private(set) var left: [NeoNavSlot: Page] = [:]
    /// The slot the next chat asked for opens over, set just before it is picked
    /// (`expectChat(over:)`).
    public private(set) var pendingOver: NeoNavSlot?

    public init() {}

    /// The next chat picked opens over `slot` rather than in Chats: Library opening a result, or a
    /// tap bringing back a chat Library had opened. Only a chat goes over another slot; anything
    /// else picked meanwhile clears it.
    public mutating func expectChat(over slot: NeoNavSlot?) {
        pendingOver = slot == .one ? nil : slot
    }

    /// Whether a selection is a chat, which may open over another slot.
    public static func isChat(_ selection: SidebarItem?) -> Bool {
        switch selection {
        case nil, .session, .bot: true
        default: false
        }
    }

    /// The slot a screen shows in: its owner (`NeoNavPlace.slot`), or the slot a chat was asked to
    /// open over.
    public func slot(for selection: SidebarItem?, parentProject: String?) -> NeoNavSlot {
        if let pendingOver, parentProject == nil, Self.isChat(selection) { return pendingOver }
        return NeoNavPlace.slot(selection: selection, showsDetail: true, parentProject: parentProject)
    }

    /// Whether the selected screen is on show (`CompactNavigation.showsDetail`): every root but
    /// slot 1's list is the selected screen itself.
    public var showsDetail: Bool { current != .one || page != nil }

    /// A screen was asked for (`CompactNavigation.pushes`): its slot comes to the front, at its root
    /// when the screen is that root, else with the screen over it.
    /// - Parameter root: each slot's root selection (`rootSelection(for:lastBoard:)`).
    public mutating func show(_ selection: SidebarItem?, parentProject: String?, slotOneIsHome: Bool = false,
                              root: (NeoNavSlot) -> SidebarItem?) {
        let slot = slot(for: selection, parentProject: parentProject)
        let over = slot != NeoNavPlace.slot(selection: selection, showsDetail: true, parentProject: parentProject) ? slot : nil
        pendingOver = nil
        bringForward(slot)
        left[slot] = nil
        if over == nil, selection == root(slot), slot != .one || (slotOneIsHome && parentProject == nil) {
            page = nil
        } else {
            page = Page(selection: selection, parentProject: parentProject, over: over)
        }
    }

    /// The selection changed without asking for a screen (Back to a project's home under its chat,
    /// a draft filed under its chat once sent): the page follows it while it stays in its slot. A
    /// chat opened over another slot follows its chat there.
    public mutating func reselected(_ selection: SidebarItem?, parentProject: String?) {
        guard let page else { return }
        if let over = page.over, over == current, parentProject == nil, Self.isChat(selection) {
            self.page = Page(selection: selection, over: over)
            return
        }
        guard NeoNavPlace.slot(selection: selection, showsDetail: true, parentProject: parentProject) == current else { return }
        self.page = Page(selection: selection, parentProject: parentProject)
    }

    /// The person went back from the page over the front slot's root (Back, the edge swipe, a tap
    /// on the lit slot).
    public mutating func popped() {
        page = nil
    }

    /// The list, in front with nothing over it: what was on show went away under the person, or a
    /// link asked for the list, or slot 1 was tapped with nothing set aside.
    public mutating func showList() {
        bringForward(.one)
        left[.one] = nil
        page = nil
    }

    /// What a tap on a slot does.
    public enum Tap: Equatable, Sendable {
        /// The lit slot: back to its root.
        case toRoot
        /// Back to the page the slot showed when it was left.
        case restore(Page)
        /// The slot's root.
        case openRoot
    }

    public func tap(_ slot: NeoNavSlot) -> Tap {
        if slot == current { return .toRoot }
        if let page = left[slot] { return .restore(page) }
        return .openRoot
    }

    /// The selection a pinned place opens as its slot's root; `nil` for slot 1, whose root is the
    /// list. A Board pin opens the last board used while its project is listed, else the
    /// gateway's default board (`NeoNavBoard`).
    public static func rootSelection(for destination: NeoNavDestination, lastBoard: String?) -> SidebarItem? {
        switch destination {
        case .chats, .bots: nil
        case .tasks: .feed
        case .routines: .tasks
        case .library: .library
        case .projects: .allProjects
        case .skills: .skills
        case .board: lastBoard.map(SidebarItem.board) ?? .allProjects
        case .needsYou: .needsYou
        }
    }

    private mutating func bringForward(_ slot: NeoNavSlot) {
        guard slot != current else { return }
        if let page { left[current] = page }
        page = nil
        current = slot
    }
}

extension NeoNavPins {
    /// The side slot 1's list shows: its pin is the list's only Chats | Bots switch, so the two
    /// never disagree.
    public func listMode(botMode: Bool) -> SidebarMode {
        destination(for: .one, botMode: botMode) == .bots ? .bots : .chats
    }
}

/// Neo's default Bot is a per-gateway preference, independent of the gateway's root profile.
public enum NeoDefaultBot {
    public static func selected(in profiles: [BotProfile], override: String?) -> BotProfile? {
        if let override, let match = profiles.first(where: { $0.name == override }) { return match }
        return profiles.first(where: \.isDefault)
    }

    public static func load(for gatewayID: UUID, from defaults: UserDefaults) -> String? {
        defaults.string(forKey: key(for: gatewayID))
    }

    public static func save(_ name: String, for gatewayID: UUID, to defaults: UserDefaults) {
        defaults.set(name, forKey: key(for: gatewayID))
    }

    private static func key(for gatewayID: UUID) -> String { "neo.defaultBot.\(gatewayID.uuidString)" }
}

/// The text and submission rules shared by the list composers.
public enum NeoSearchOrAsk {
    public enum Place: CaseIterable, Sendable {
        case home, chats, tasks, library, needsYou, board, projects, skills, routines

        public var opensManagementChat: Bool { self == .tasks || self == .needsYou }

        public var onlyAsks: Bool {
            switch self {
            case .board, .projects, .skills, .routines: true
            default: false
            }
        }

        public var composerShortcut: Shortcut? {
            switch self {
            case .home, .chats: .chatCreation
            case .board: .newCard
            case .projects: .newProject
            case .routines: .newAutomation
            default: nil
            }
        }

        /// The screen's name as the Bot sees it in front of a message; nil where the words go as typed.
        /// Fixed English, since it is read by the Bot, not shown in the app.
        public var contextLabel: String? {
            switch self {
            case .home, .chats: nil
            case .tasks: "Tasks"
            case .needsYou: "Needs You"
            case .library: "Library"
            case .board: "Board"
            case .projects: "Projects"
            case .skills: "Skills"
            case .routines: "Routines"
            }
        }

        public func composerTarget(hasDefaultBot: Bool, projectID: String? = nil) -> ComposerTarget? {
            if self == .projects, let projectID { return .projectChat(projectID) }
            if self == .chats { return .newChat }
            if opensManagementChat { return hasDefaultBot ? .managementChat : nil }
            return hasDefaultBot ? .botChat : .newChat
        }
    }

    /// What a message sent to the default Bot from a screen says about where it came from, so the
    /// Bot reads "[Board · Neo] add a card for…" in its Bot Chat. A new chat (Chats, an open
    /// project, no default Bot) and Home send the words as typed.
    public static func message(_ text: String, from place: Place, detail: String? = nil,
                               to target: ComposerTarget) -> String? {
        guard let message = message(text) else { return nil }
        guard target == .botChat || target == .managementChat, let label = place.contextLabel else { return message }
        let detail = detail?.trimmingCharacters(in: .whitespacesAndNewlines)
        let context = detail.map { $0.isEmpty ? label : "\(label) · \($0)" } ?? label
        return "[\(context)] \(message)"
    }

    public enum Shortcut: Equatable, Sendable {
        case chatCreation, newCard, newProject, newAutomation
    }

    public enum ComposerTarget: Equatable, Sendable {
        case newChat, botChat, managementChat, projectChat(String)

        public var supportsModelPicker: Bool { self != .botChat }
    }

    public static func matches(_ query: String, in fields: String?...) -> Bool {
        guard let query = message(query) else { return true }
        return fields.contains { $0?.localizedStandardContains(query) == true }
    }

    /// The list shows search results while the text has more than spaces, as the search field did.
    public static func searches(_ text: String) -> Bool {
        !text.trimmingCharacters(in: .whitespaces).isEmpty
    }

    /// The message a new chat starts with on Send; nil for blank text, where Send does nothing.
    public static func message(_ text: String) -> String? {
        let message = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return message.isEmpty ? nil : message
    }

    public static func hasSendInput(_ text: String, dictationIsListening: Bool) -> Bool {
        dictationIsListening || message(text) != nil
    }

    public static func insertingDictation(_ words: String, in text: String, replacing selection: Range<String.Index>) -> String {
        guard let words = message(words) else { return text }
        let leading = text[..<selection.lowerBound]
        let trailing = text[selection.upperBound...]
        let spaceBefore = leading.last.map { !$0.isWhitespace } == true ? " " : ""
        let spaceAfter = trailing.first.map { !$0.isWhitespace && !$0.isPunctuation } == true ? " " : ""
        return String(leading) + spaceBefore + words + spaceAfter + trailing
    }
}

public struct NeoScrollSample: Equatable, Sendable {
    public let position: Double
    private let topInset: Double
    private let bottomInset: Double
    private let viewportHeight: Double

    public init(offset: Double, topInset: Double, bottomInset: Double, viewportHeight: Double) {
        position = offset + topInset
        self.topInset = topInset
        self.bottomInset = bottomInset
        self.viewportHeight = viewportHeight
    }

    public func hasSameLayout(as previous: Self) -> Bool {
        topInset == previous.topInset && bottomInset == previous.bottomInset && viewportHeight == previous.viewportHeight
    }
}

public struct NeoHeaderVisibility: Sendable {
    public private(set) var isVisible = true
    private var reference: Double?

    public init() {}

    public mutating func begin(at position: Double) { reference = max(0, position) }

    public mutating func rebase(at position: Double) {
        if reference != nil { begin(at: position) }
    }

    public mutating func end() { reference = nil }

    public mutating func toggle() { isVisible.toggle() }

    public mutating func scroll(to position: Double) {
        guard let reference else { return }
        if position < -1 {
            self.reference = 0
            isVisible = true
            return
        }
        let position = max(0, position)
        let delta = position - reference
        guard abs(delta) > 16 || (position <= 1 && delta < 0) else { return }
        self.reference = position
        isVisible = delta < 0
    }
}

/// The Only choices for compact Neo's Chats menu and Bots pills.
public enum NeoListPills {
    public static let filters: [InboxFilter] = [.unread, .needsYou, .running]
    public static let chatFilters: [InboxFilter] = [.unread, .running]

    public static func effectiveChatFilter(_ stored: InboxFilter, compact: Bool) -> InboxFilter {
        !compact || chatFilters.contains(stored) ? stored : .all
    }

    /// One filter at a time: a tap turns a pill on, or the one that's on off.
    public static func toggled(_ current: InboxFilter, tapping filter: InboxFilter) -> InboxFilter {
        current == filter ? .all : filter
    }
}
