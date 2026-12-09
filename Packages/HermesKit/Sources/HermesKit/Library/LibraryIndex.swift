import Foundation

// Library (`docs/neo-library.md`): what the Bots and chats made, gathered from the chats the app
// already reads. The gateway has no store of artifacts, media or files, so the device keeps a small
// index of where each one is: metadata only (titles, kinds, the chat, the date, ids), never what a
// message said. It is per gateway, rebuilt from the chats whenever it is lost, and removed with
// the gateway.

/// Library's sections, in the order they show.
public enum LibrarySection: String, CaseIterable, Sendable, Codable {
    case chats, artifacts, media, files
}

/// One thing a chat produced: an artifact in a reply, a picture or video, or a file a reply named.
public struct LibraryEntry: Codable, Hashable, Sendable, Identifiable {
    public enum Kind: String, Codable, Sendable {
        case artifact, picture, video, file
    }

    public var kind: Kind
    /// The artifact's title, the media's description, or the file's name.
    public var title: String
    /// What it is, lower case: an artifact's kind or code language ("html", "svg", "swift"), a
    /// file's extension ("pdf"). The screen names it.
    public var format: String
    /// An artifact's slug; the gateway path of a picture, video or file (a widget's may be relative
    /// to the chat's folder); or a widget's https address for media on the web.
    public var ref: String
    /// An artifact's versions in the chat's newest page; 1 for the rest.
    public var versions: Int
    /// The chat it came from, as the profile that keeps it stores it.
    public var sessionID: String
    /// `default` for Hermes's own chats, else the Bot's profile.
    public var profile: String
    public var chatTitle: String?
    /// When the reply that made it (its latest version) was written.
    public var at: Date?

    public init(kind: Kind, title: String, format: String, ref: String, versions: Int = 1, sessionID: String,
                profile: String, chatTitle: String? = nil, at: Date? = nil) {
        self.kind = kind
        self.title = title
        self.format = format
        self.ref = ref
        self.versions = versions
        self.sessionID = sessionID
        self.profile = profile
        self.chatTitle = chatTitle
        self.at = at
    }

    public var id: String { "\(profile)|\(sessionID)|\(kind.rawValue)|\(ref)" }

    public var section: LibrarySection {
        switch kind {
        case .artifact: .artifacts
        case .picture, .video: .media
        case .file: .files
        }
    }

    /// Media on the web (a widget's https picture): it loads only after a tap, in its chat.
    public var isWeb: Bool { ref.lowercased().hasPrefix("https://") }

    /// A gateway path that names the file on its own, so it can be read outside its chat.
    public var isAbsolutePath: Bool { ref.hasPrefix("/") || ref.hasPrefix("~/") }

    /// Its chat's key in the index (`LibraryIndex.marks`).
    public var chatKey: String { LibraryIndex.chatKey(profile: profile, sessionID: sessionID) }
}

/// A gateway's Library on this device: the items, and when each chat they came from last changed,
/// so a chat that hasn't moved isn't read again.
public struct LibraryIndex: Codable, Equatable, Sendable {
    /// Bumped when the shape changes: an index of another version is dropped and built again.
    public static let currentVersion = 1
    /// Bounds, so the file stays small: the newest items, and the chats they came from.
    public static let maxItems = 600
    public static let maxChats = 400

    public private(set) var version: Int
    public private(set) var items: [LibraryEntry]
    /// Each read chat's last activity (seconds since 1970), by `chatKey`.
    public private(set) var marks: [String: Double]

    public init(items: [LibraryEntry] = [], marks: [String: Double] = [:]) {
        version = Self.currentVersion
        self.items = items
        self.marks = marks
    }

    public static func chatKey(profile: String, sessionID: String) -> String { "\(profile)|\(sessionID)" }

    public var isEmpty: Bool { items.isEmpty }

    /// Whether a listed chat needs reading: never read, or active since.
    public func needsRead(_ key: String, lastActive: Date?) -> Bool {
        guard let mark = marks[key] else { return true }
        guard let lastActive else { return false }
        return lastActive.timeIntervalSince1970 > mark + 0.5
    }

    /// A chat read again: its items replace the ones it had.
    public mutating func apply(_ found: [LibraryEntry], chat key: String, lastActive: Date?) {
        items.removeAll { $0.chatKey == key }
        items.append(contentsOf: found)
        marks[key] = lastActive?.timeIntervalSince1970 ?? marks[key] ?? 0
        trim()
    }

    /// The newest items and chats only.
    private mutating func trim() {
        items.sort { ($0.at ?? .distantPast) > ($1.at ?? .distantPast) }
        if items.count > Self.maxItems { items.removeLast(items.count - Self.maxItems) }
        if marks.count > Self.maxChats {
            let kept = marks.sorted { $0.value > $1.value }.prefix(Self.maxChats)
            marks = Dictionary(uniqueKeysWithValues: kept.map { ($0.key, $0.value) })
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
    /// Chats listed per profile, as Tasks reads them.
    public static let chatsPerProfile = 30
    /// Profiles read: Hermes and at most this many Bots.
    public static let maxBots = 12
    /// Transcript reads per refresh.
    public static let readsPerRefresh = 12
    /// Rows read from each chat: its newest page.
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
    }

    public static func toRead(_ candidates: [Candidate], index: LibraryIndex, limit: Int = readsPerRefresh) -> [Candidate] {
        var seen = Set<String>()
        return candidates
            .filter { seen.insert($0.key).inserted && index.needsRead($0.key, lastActive: $0.lastActive) }
            .sorted { ($0.lastActive ?? .distantPast) > ($1.lastActive ?? .distantPast) }
            .prefix(max(0, limit))
            .map { $0 }
    }
}
