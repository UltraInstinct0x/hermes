import Foundation

/// Hermes Neo's iPhone navigation (`docs/neo-interface.md`, Bottom navigation): four icon slots under
/// the composer. A tap opens what the slot has pinned; a long-press offers the slot's other places
/// and pins the one picked. The slot that is lit follows the screen on show, so a link or a launch
/// flag lights the slot that owns its screen without touching a pin.
public enum NeoNavSlot: Int, CaseIterable, Sendable {
    case one = 1, two, three, four
}

/// A place a slot can open.
public enum NeoNavDestination: String, CaseIterable, Sendable {
    case chats, bots, tasks, routines, library, board, projects, skills, needsYou

    /// The slot that offers it.
    public var slot: NeoNavSlot {
        switch self {
        case .chats, .bots: .one
        case .tasks, .routines: .two
        case .library, .board, .projects, .skills: .three
        case .needsYou: .four
        }
    }

    /// Bots, Tasks and the Board come over Bot Mode: without it they leave their slot's options.
    public var needsBotMode: Bool {
        switch self {
        case .bots, .tasks, .board: true
        default: false
        }
    }
}

/// What each slot opens, kept per device (`NeoNavPinStore`). Only the person's own picks are
/// stored: an unpinned slot follows its default, so a later default reaches it. A pick that isn't
/// offered now (Board without Bot Mode, or a place a newer build added) falls back to the default
/// and is kept, so it comes back when it is offered again.
public struct NeoNavPins: Equatable, Sendable {
    /// Raw destination values by slot number.
    public private(set) var picks: [Int: String]
    /// The one-time "touch and hold" hint has been shown and put away.
    public private(set) var hasSeenHoldHint: Bool

    public init(picks: [Int: String] = [:], hasSeenHoldHint: Bool = false) {
        self.picks = picks
        self.hasSeenHoldHint = hasSeenHoldHint
    }

    /// The slot's places, in the order the long-press row shows them.
    public static func options(for slot: NeoNavSlot, botMode: Bool) -> [NeoNavDestination] {
        let all: [NeoNavDestination] = switch slot {
        case .one: [.chats, .bots]
        case .two: [.tasks, .routines]
        case .three: [.library, .board, .projects, .skills]
        case .four: [.needsYou]
        }
        return botMode ? all : all.filter { !$0.needsBotMode }
    }

    /// What an unpinned slot opens. Slot 2 opens Routines without Bot Mode, its only option then;
    /// slot 3 opens Library, which says what it needs when Bot Mode is off (`docs/neo-library.md` §5).
    public static func defaultDestination(for slot: NeoNavSlot, botMode: Bool) -> NeoNavDestination {
        switch slot {
        case .one: botMode ? .bots : .chats
        case .two: botMode ? .tasks : .routines
        case .three: .library
        case .four: .needsYou
        }
    }

    /// A long-press offers a choice only where there is one: never on Needs You, nor on slots 1
    /// and 2 without Bot Mode.
    public static func offersChoice(_ slot: NeoNavSlot, botMode: Bool) -> Bool {
        options(for: slot, botMode: botMode).count > 1
    }

    /// What a tap on the slot opens now.
    public func destination(for slot: NeoNavSlot, botMode: Bool) -> NeoNavDestination {
        let offered = Self.options(for: slot, botMode: botMode)
        if let raw = picks[slot.rawValue], let pick = NeoNavDestination(rawValue: raw), offered.contains(pick) {
            return pick
        }
        return Self.defaultDestination(for: slot, botMode: botMode)
    }

    /// Pins a place to its own slot. Needs You is fixed and takes no pin.
    public mutating func pin(_ destination: NeoNavDestination) {
        guard destination.slot != .four else { return }
        picks[destination.slot.rawValue] = destination.rawValue
    }

    /// Whether to show the one-time hint: only while some slot offers a choice.
    public func showsHoldHint(botMode: Bool) -> Bool {
        !hasSeenHoldHint && NeoNavSlot.allCases.contains { Self.offersChoice($0, botMode: botMode) }
    }

    public mutating func holdHintSeen() {
        hasSeenHoldHint = true
    }
}

/// Where the window is, in the nav's terms (compact widths, where every screen belongs to one
/// slot's stack, `NeoNavStacks`).
public enum NeoNavPlace {
    /// The slot that owns the screen on show: the list and every chat are slot 1's, a chat opened
    /// from a project's home is slot 3's like the project.
    /// - Parameters:
    ///   - showsDetail: the selected screen is on show (`CompactNavigation.showsDetail`); without it
    ///     the list is.
    ///   - parentProject: the project home a chat was opened from (`CompactNavigation.parentProject`).
    public static func slot(selection: SidebarItem?, showsDetail: Bool, parentProject: String? = nil) -> NeoNavSlot {
        guard showsDetail else { return .one }
        switch selection {
        case nil, .session, .bot, .botChat: return parentProject == nil ? .one : .three
        case .group: return .one
        case .feed, .tasks: return .two
        case .library, .allProjects, .project, .board, .skills: return .three
        case .needsYou: return .four
        }
    }
}

/// The board a Board pin opens.
public enum NeoNavBoard {
    private static func key(_ gateway: UUID) -> String { "neo.nav.lastBoard.\(gateway.uuidString)" }

    public static func lastUsed(for gateway: UUID, in defaults: UserDefaults = .standard) -> String? {
        defaults.string(forKey: key(gateway))
    }

    public static func remember(_ address: String, for gateway: UUID, in defaults: UserDefaults = .standard) {
        defaults.set(address, forKey: key(gateway))
    }

    public static func switchSelection(to board: BoardInfo) -> SidebarItem {
        .board(BoardAddress.bySlug(board.slug))
    }

    /// The last board addressed by slug, or by project ID while its project is still listed.
    /// With no board used yet, or its project gone, the gateway's
    /// default board. Opening a project's board creates it when it's missing, so a gone project
    /// is never guessed; the default board is opened by its slug and never created.
    public static func project(lastUsed: String?, listed: (String) -> Bool) -> String {
        if let lastUsed, BoardAddress.slug(lastUsed) != nil || listed(lastUsed) { return lastUsed }
        return BoardAddress.projectless(BoardAddress.defaultSlug)
    }

    /// The Mac's View → Board keeps the project shortcut, and otherwise acts like the Board pin.
    /// A standalone board is already at its root: there is no project home to go back to.
    public static func macCommand(selection: SidebarItem?, currentProject: String?, lastUsed: String?,
                                  listed: (String) -> Bool) -> SidebarItem {
        if case .board(let address) = selection {
            if BoardAddress.slug(address) == nil { return .project(address) }
            if let currentProject, BoardAddress.slug(currentProject) == nil, listed(currentProject) {
                return .project(currentProject)
            }
            return .board(address)
        }
        return .board(currentProject ?? project(lastUsed: lastUsed, listed: listed))
    }

    /// The default has its own Board row; the other standalone boards get named rows.
    public static func additionalStandaloneBoards(_ boards: [BoardInfo]) -> [BoardInfo] {
        boards.filter { $0.projectID == nil && $0.slug != BoardAddress.defaultSlug }
    }
}

/// Saves the pins in the device's defaults, never per gateway.
public enum NeoNavPinStore {
    public static let key = "neo.nav.pins"

    private struct Stored: Codable {
        var picks: [String: String]
        var hintSeen: Bool
    }

    public static func load(from defaults: UserDefaults) -> NeoNavPins {
        guard let data = defaults.data(forKey: key),
              let stored = try? JSONDecoder().decode(Stored.self, from: data) else { return NeoNavPins() }
        let picks = Dictionary(uniqueKeysWithValues: stored.picks.compactMap { key, value in
            Int(key).map { ($0, value) }
        })
        return NeoNavPins(picks: picks, hasSeenHoldHint: stored.hintSeen)
    }

    public static func save(_ pins: NeoNavPins, to defaults: UserDefaults) {
        let stored = Stored(picks: Dictionary(uniqueKeysWithValues: pins.picks.map { (String($0.key), $0.value) }),
                            hintSeen: pins.hasSeenHoldHint)
        guard let data = try? JSONEncoder().encode(stored) else { return }
        defaults.set(data, forKey: key)
    }
}
