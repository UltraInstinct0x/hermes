import Foundation

/// The pills over Library (`docs/neo-library.md` §1). Library's browse offers All, Media, Artifacts,
/// Files and Links; its search adds Chats. The chat list's search keeps today's filters (Chats,
/// Projects, Bots, Routines) before the kinds. One is on at a time.
public enum LibraryScope: String, CaseIterable, Sendable {
    case all, chats, projects, bots, routines, media, artifacts, files, links

    /// Where the pills show.
    public enum Place: Sendable {
        case browse, search, chatList
    }

    /// The one section this pill shows; nil for All, which shows every section.
    public var section: LibrarySection? {
        switch self {
        case .all: nil
        case .chats, .projects, .bots, .routines: .chats
        case .media: .media
        case .artifacts: .artifacts
        case .files: .files
        case .links: .links
        }
    }

    public func shows(_ section: LibrarySection) -> Bool {
        self.section.map { $0 == section } ?? true
    }

    /// The pills offered in a place: Projects only with projects, Bots only with Bot Mode.
    public static func offered(_ place: Place, hasProjects: Bool = false, hasBotMode: Bool = false) -> [LibraryScope] {
        switch place {
        case .browse: [.all, .media, .artifacts, .files, .links]
        case .search: [.all, .chats, .artifacts, .files, .media, .links]
        case .chatList:
            [.all, .chats] + (hasProjects ? [.projects] : []) + (hasBotMode ? [.bots] : [])
                + [.routines, .artifacts, .media, .files, .links]
        }
    }
}

/// The Any Bot and Any chat menus: one Bot (profile) and one chat, or any.
public struct LibraryFilter: Equatable, Sendable {
    public var profile: String?
    public var chatKey: String?

    public init(profile: String? = nil, chatKey: String? = nil) {
        self.profile = profile
        self.chatKey = chatKey
    }

    public var isAny: Bool { profile == nil && chatKey == nil }

    public func keeps(_ item: LibraryEntry) -> Bool {
        (profile.map { $0 == item.profile } ?? true) && (chatKey.map { $0 == item.chatKey } ?? true)
    }

    /// The Bots with something in Library, by the most recent item first.
    public static func profiles(in items: [LibraryEntry]) -> [String] {
        var seen = Set<String>()
        return LibraryQuery.newestFirst(items).compactMap { seen.insert($0.profile).inserted ? $0.profile : nil }
    }

    /// The chats with something in Library (of the chosen Bot), newest first, at most `limit`.
    public static func chats(in items: [LibraryEntry], profile: String?, limit: Int = 30) -> [(key: String, title: String?, profile: String)] {
        var seen = Set<String>()
        return LibraryQuery.newestFirst(items)
            .filter { profile == nil || $0.profile == profile }
            .compactMap { seen.insert($0.chatKey).inserted ? (key: $0.chatKey, title: $0.chatTitle, profile: $0.profile) : nil }
            .prefix(limit)
            .map { $0 }
    }
}

/// What a format is called on a row: "HTML", "SVG", "Table", "Markdown", "Python"…
public enum LibraryFormat {
    /// An artifact's format from its code fence's language: tables and documents by what they are.
    public static func artifactFormat(language: String) -> String {
        switch language.lowercased() {
        case "": "code"
        case "csv", "tsv": "table"
        case "md", "markdown": "markdown"
        default: language.lowercased()
        }
    }

    public static func name(_ format: String) -> String {
        switch format.lowercased() {
        case "html", "svg", "json", "css", "sql", "xml", "yaml", "toml": format.uppercased()
        case "table": "Table"
        case "markdown": "Markdown"
        case "js", "javascript": "JavaScript"
        case "ts", "typescript": "TypeScript"
        case "py": "Python"
        case "sh", "bash", "zsh": "Shell"
        case "code": "Code"
        default: format.count <= 3 ? format.uppercased() : format.prefix(1).uppercased() + format.dropFirst()
        }
    }
}

/// Finding and listing Library's items: matching a query, a section's newest, and the counts on the
/// pills.
public enum LibraryQuery {
    /// Items whose title, chat title, format or file path holds every word of `query` (case and
    /// diacritics ignored), newest first.
    public static func matches(_ query: String, in items: [LibraryEntry]) -> [LibraryEntry] {
        let words = query.split(whereSeparator: \.isWhitespace).map(String.init)
        guard !words.isEmpty else { return [] }
        return newestFirst(items.filter { item in
            let fields = [item.title, item.chatTitle ?? "", item.format,
                          item.kind == .artifact || item.isWeb ? "" : item.ref, item.kind == .link ? item.ref : ""]
            return words.allSatisfy { word in
                fields.contains { $0.range(of: word, options: [.caseInsensitive, .diacriticInsensitive]) != nil }
            }
        })
    }

    /// A section's items, newest first; at most `limit` of them when given (browse shows a few, See
    /// all shows them all).
    public static func section(_ section: LibrarySection, in items: [LibraryEntry], limit: Int? = nil) -> [LibraryEntry] {
        let found = newestFirst(items.filter { $0.section == section })
        return limit.map { Array(found.prefix($0)) } ?? found
    }

    /// How many items each section has.
    public static func counts(_ items: [LibraryEntry]) -> [LibrarySection: Int] {
        items.reduce(into: [:]) { $0[$1.section, default: 0] += 1 }
    }

    /// What browse shows of each section: one row of three tiles, three rows of the rest.
    public static func browseLimit(_: LibrarySection) -> Int {
        3
    }

    static func newestFirst(_ items: [LibraryEntry]) -> [LibraryEntry] {
        items.sorted { ($0.at ?? .distantPast) > ($1.at ?? .distantPast) }
    }
}

extension LibraryFormat {
    /// When, as a list row says it: the time today, "Yesterday", the weekday this week, else the date.
    public static func stamp(_ date: Date, now: Date = .now, calendar: Calendar = .current, locale: Locale = .current) -> String {
        if calendar.isDate(date, inSameDayAs: now) {
            return date.formatted(Date.FormatStyle(date: .omitted, time: .shortened, locale: locale, calendar: calendar,
                                                   timeZone: calendar.timeZone))
        }
        if let yesterday = calendar.date(byAdding: .day, value: -1, to: now), calendar.isDate(date, inSameDayAs: yesterday) {
            return String(localized: "Yesterday")
        }
        let days = calendar.dateComponents([.day], from: calendar.startOfDay(for: date), to: calendar.startOfDay(for: now)).day ?? 0
        var style = Date.FormatStyle(locale: locale, calendar: calendar, timeZone: calendar.timeZone)
        if days > 0, days < 7 { return date.formatted(style.weekday(.abbreviated)) }
        style = calendar.isDate(date, equalTo: now, toGranularity: .year) ? style.day().month(.abbreviated)
            : style.day().month(.abbreviated).year()
        return date.formatted(style)
    }
}
