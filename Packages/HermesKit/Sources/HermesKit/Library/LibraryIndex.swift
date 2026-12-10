import Foundation

// Library (`docs/neo-library.md`): what the Bots and chats made, gathered from the chats the app
// already reads. The gateway has no store of artifacts, media or files, so the device keeps a small
// index of where each one is: metadata only (titles, kinds, the chat, the date, ids), never what a
// message said. It is per gateway, rebuilt from the chats whenever it is lost, and removed with
// the gateway.

/// Library's sections. `browseOrder` is the order browse shows them in.
public enum LibrarySection: String, CaseIterable, Sendable, Codable {
    case chats, media, artifacts, files, links

    /// What Library shows with no query: Media, Artifacts, Files, then Links.
    public static let browseOrder: [LibrarySection] = [.media, .artifacts, .files, .links]
}

/// One thing a chat produced: an artifact in a reply, a picture or video, a file a reply named or
/// the person attached, or a web link a reply gave.
public struct LibraryEntry: Codable, Hashable, Sendable, Identifiable {
    public enum Kind: String, Codable, Sendable {
        case artifact, picture, video, file, link
    }

    public var kind: Kind
    /// The artifact's title, the media's description, the file's name, or the link's words.
    public var title: String
    /// What it is, lower case: an artifact's kind or code language ("html", "svg", "markdown",
    /// "table", "swift"), a file's extension ("pdf"), a link's host. The screen names it.
    public var format: String
    /// An artifact's slug; the gateway path of a picture, video or file (a widget's or a preview's
    /// may be relative to the chat's folder); an attached file's name (`attached:`); or an https address.
    public var ref: String
    /// An artifact's versions in the pages of its chat read so far; 1 for the rest.
    public var versions: Int
    /// The chat it came from, as the profile that keeps it stores it.
    public var sessionID: String
    /// `default` for Hermes's own chats, else the Bot's profile.
    public var profile: String
    public var chatTitle: String?
    /// When the message that made it (its latest version) was written.
    public var at: Date?
    /// The person attached it to a message of theirs ("from: you"), rather than a reply naming it.
    public var fromPerson: Bool

    public init(kind: Kind, title: String, format: String, ref: String, versions: Int = 1, sessionID: String,
                profile: String, chatTitle: String? = nil, at: Date? = nil, fromPerson: Bool = false) {
        self.kind = kind
        self.title = title
        self.format = format
        self.ref = ref
        self.versions = versions
        self.sessionID = sessionID
        self.profile = profile
        self.chatTitle = chatTitle
        self.at = at
        self.fromPerson = fromPerson
    }

    public var id: String { "\(profile)|\(sessionID)|\(kind.rawValue)|\(ref)" }

    public var section: LibrarySection {
        switch kind {
        case .artifact: .artifacts
        case .picture, .video: .media
        case .file: .files
        case .link: .links
        }
    }

    /// An address on the web (a widget's https picture, or a link): it opens only through `WebLink`.
    public var isWeb: Bool { ref.lowercased().hasPrefix("https://") }

    /// A gateway path that names the file on its own, so it can be read outside its chat.
    public var isAbsolutePath: Bool { ref.hasPrefix("/") || ref.hasPrefix("~/") }

    /// Its chat's key in the index (`LibraryIndex.marks`).
    public var chatKey: String { LibraryIndex.chatKey(profile: profile, sessionID: sessionID) }
}

/// A gateway's Library on this device: the items; when each chat they came from last changed, so a
/// chat that hasn't moved isn't read again; and how far back each chat and each Bot's chat list has
/// been read, so the index fills in the past a few pages at a time and picks up where it stopped.
public struct LibraryIndex: Codable, Equatable, Sendable {
    /// Bumped when the shape changes: an index of another version is dropped and built again.
    public static let currentVersion = 2
    /// Bounds, so the file stays small: the newest items, and the chats they came from.
    public static let maxItems = 3000
    public static let maxChats = 1000

    /// How far back a chat has been read: rows counted back from its newest, and whether its first
    /// row was reached (or the bound was).
    public struct Depth: Codable, Equatable, Sendable {
        public var rows: Int
        public var complete: Bool

        public init(rows: Int, complete: Bool) {
            self.rows = rows
            self.complete = complete
        }
    }

    /// A chat Library knows of, listed once, so the past can be read after the list moved on.
    public struct Chat: Codable, Equatable, Sendable {
        public var profile: String
        public var sessionID: String
        public var title: String?
        public var lastActive: Date?

        public init(profile: String, sessionID: String, title: String? = nil, lastActive: Date? = nil) {
            self.profile = profile
            self.sessionID = sessionID
            self.title = title
            self.lastActive = lastActive
        }

        public var key: String { LibraryIndex.chatKey(profile: profile, sessionID: sessionID) }
    }

    public private(set) var version: Int
    public private(set) var items: [LibraryEntry]
    /// Each read chat's last activity (seconds since 1970), by `chatKey`.
    public private(set) var marks: [String: Double]
    /// How far back each chat was read, by `chatKey`.
    public private(set) var depths: [String: Depth]
    /// Every chat listed so far, by `chatKey`.
    public private(set) var chats: [String: Chat]
    /// How far each Bot's chat list was read (`GET /api/sessions` `offset`), by profile.
    public private(set) var lists: [String: Depth]

    public init(items: [LibraryEntry] = [], marks: [String: Double] = [:]) {
        version = Self.currentVersion
        self.items = items
        self.marks = marks
        depths = [:]
        chats = [:]
        lists = [:]
    }

    public static func chatKey(profile: String, sessionID: String) -> String { "\(profile)|\(sessionID)" }

    public var isEmpty: Bool { items.isEmpty }

    /// Whether a listed chat needs its newest page read: never read, or active since.
    public func needsRead(_ key: String, lastActive: Date?) -> Bool {
        guard let mark = marks[key] else { return true }
        guard let lastActive else { return false }
        return lastActive.timeIntervalSince1970 > mark + 0.5
    }

    /// Chats listed: kept so their past can be read later, their titles and activity updated.
    public mutating func know(_ listed: [Chat]) {
        for chat in listed { chats[chat.key] = chat }
        trim()
    }

    /// A chat's newest page read: what it found joins what older pages found (`merge`), its mark
    /// moves, and a chat read for the first time starts its depth at that page.
    public mutating func apply(_ found: [LibraryEntry], chat key: String, lastActive: Date?, rows: Int, reachedStart: Bool) {
        merge(found)
        marks[key] = lastActive?.timeIntervalSince1970 ?? marks[key] ?? 0
        if depths[key] == nil { depths[key] = Depth(rows: rows, complete: reachedStart) }
        trim()
    }

    /// An older page of a chat read, `rows` further back.
    public mutating func applyOlder(_ found: [LibraryEntry], chat key: String, rows: Int, reachedStart: Bool) {
        merge(found)
        let read = (depths[key]?.rows ?? 0) + rows
        depths[key] = Depth(rows: read, complete: reachedStart || read >= LibraryBackfill.maxRowsPerChat)
        trim()
    }

    /// A chat that is gone (404): nothing of it stays.
    public mutating func forget(chat key: String) {
        items.removeAll { $0.chatKey == key }
        marks[key] = nil
        depths[key] = nil
        chats[key] = nil
    }

    /// A page of a Bot's chat list read, `count` rows at `offset`.
    public mutating func listed(profile: String, offset: Int, count: Int, pageSize: Int) {
        let read = offset + count
        lists[profile] = Depth(rows: read, complete: count < pageSize || read >= LibraryBackfill.maxChatsPerProfile)
    }

    /// One item per id: a newer find replaces an older one; an artifact keeps the most versions
    /// any page saw.
    private mutating func merge(_ found: [LibraryEntry]) {
        var byID = Dictionary(items.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        for entry in found {
            guard let existing = byID[entry.id] else {
                byID[entry.id] = entry
                continue
            }
            var kept = (existing.at ?? .distantPast) >= (entry.at ?? .distantPast) ? existing : entry
            kept.versions = max(existing.versions, entry.versions)
            byID[entry.id] = kept
        }
        items = Array(byID.values)
    }

    /// The newest items and chats only.
    private mutating func trim() {
        items.sort { ($0.at ?? .distantPast, $0.id) > ($1.at ?? .distantPast, $1.id) }
        if items.count > Self.maxItems { items.removeLast(items.count - Self.maxItems) }
        if chats.count > Self.maxChats {
            let kept = chats.values.sorted { ($0.lastActive ?? .distantPast) > ($1.lastActive ?? .distantPast) }.prefix(Self.maxChats)
            chats = Dictionary(uniqueKeysWithValues: kept.map { ($0.key, $0) })
        }
        if marks.count > Self.maxChats {
            let kept = marks.sorted { $0.value > $1.value }.prefix(Self.maxChats)
            marks = Dictionary(uniqueKeysWithValues: kept.map { ($0.key, $0.value) })
            depths = depths.filter { marks[$0.key] != nil }
        }
    }

    /// Reads a saved index; one that is damaged or of another version starts empty.
    public static func decode(_ data: Data) -> LibraryIndex {
        guard let index = try? JSONDecoder().decode(LibraryIndex.self, from: data), index.version == currentVersion else {
            return LibraryIndex()
        }
        return index
    }

    public func encoded() -> Data? {
        try? JSONEncoder().encode(self)
    }
}

/// Which listed chats a refresh reads (`docs/neo-library.md` §2): the ones that changed since they
/// were read, newest first, at most `limit` of them; the rest wait for the next refresh.
public enum LibraryRefresh {
    /// Chats listed per page of a Bot's list, as Tasks reads them.
    public static let chatsPerProfile = 30
    /// Profiles read: Hermes and at most this many Bots.
    public static let maxBots = 12
    /// Newest-page reads per refresh.
    public static let readsPerRefresh = 12
    /// Rows read from each chat's newest page.
    public static let rowsPerChat = 60

    public struct Candidate: Hashable, Sendable {
        public var profile: String
        public var sessionID: String
        public var title: String?
        public var lastActive: Date?

        public init(profile: String, sessionID: String, title: String? = nil, lastActive: Date? = nil) {
            self.profile = profile
            self.sessionID = sessionID
            self.title = title
            self.lastActive = lastActive
        }

        public var key: String { LibraryIndex.chatKey(profile: profile, sessionID: sessionID) }

        public var chat: LibraryIndex.Chat {
            LibraryIndex.Chat(profile: profile, sessionID: sessionID, title: title, lastActive: lastActive)
        }
    }

    public static func toRead(_ candidates: [Candidate], index: LibraryIndex, limit: Int = readsPerRefresh) -> [Candidate] {
        var seen = Set<String>()
        return candidates
            .filter { seen.insert($0.key).inserted && index.needsRead($0.key, lastActive: $0.lastActive) }
            .sorted { ($0.lastActive ?? .distantPast) > ($1.lastActive ?? .distantPast) }
            .prefix(max(0, limit))
            .map { $0 }
    }

    /// A chat Library lists: never a Bot's own work (routines, Board workers, helpers: Tasks has
    /// those), nor a tool's one-shot session.
    public static func lists(source: String?) -> Bool {
        guard TaskFeedSource(source: source) == nil else { return false }
        return source?.lowercased() != "tool"
    }
}

/// Reading the past (`docs/neo-library.md` §2): a few older pages each pass, newest chats first, and
/// each Bot's chat list further back, until every chat is read to its start or the bounds are met.
public enum LibraryBackfill {
    /// Rows per older page (Hermes's `GET /api/sessions/{id}/messages` allows 500).
    public static let pageRows = 200
    /// Older pages read per pass.
    public static let pagesPerPass = 6
    /// Pages of chat lists read per pass.
    public static let listPagesPerPass = 2
    /// The bound: how far back one chat is read, and how many chats each Bot lists.
    public static let maxRowsPerChat = 3000
    public static let maxChatsPerProfile = 300

    /// The chats whose past is still to read, newest first: read once already (their newest page
    /// set where the past starts), not complete.
    public static func next(_ index: LibraryIndex, limit: Int = pagesPerPass) -> [LibraryIndex.Chat] {
        index.chats.values
            .filter { chat in index.depths[chat.key].map { !$0.complete } ?? false }
            .sorted { ($0.lastActive ?? .distantPast, $0.key) > ($1.lastActive ?? .distantPast, $1.key) }
            .prefix(max(0, limit))
            .map { $0 }
    }

    /// The Bots whose chat list has more pages, and the offset of the next one.
    public static func nextLists(_ index: LibraryIndex, profiles: [String], limit: Int = listPagesPerPass) -> [(profile: String, offset: Int)] {
        profiles.compactMap { profile -> (String, Int)? in
            guard let depth = index.lists[profile] else { return nil }
            return depth.complete ? nil : (profile, depth.rows)
        }
        .prefix(max(0, limit))
        .map { (profile: $0.0, offset: $0.1) }
    }

    /// What's left to read: chats never read, chats whose past isn't read, lists with more pages.
    public static func remaining(_ index: LibraryIndex, candidates: [LibraryRefresh.Candidate], profiles: [String]) -> Int {
        LibraryRefresh.toRead(candidates, index: index, limit: .max).count
            + index.chats.values.filter { chat in index.depths[chat.key].map { !$0.complete } ?? false }.count
            + profiles.filter { index.lists[$0].map { !$0.complete } ?? false }.count
    }
}
