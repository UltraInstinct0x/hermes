import Foundation

/// The filter pills over Library's search (`docs/neo-library.md` §3): today's search filters (All,
/// Chats, Projects, Bots, Routines), then one per kind Library adds. One is on at a time.
public enum LibraryScope: String, CaseIterable, Sendable {
    case all, chats, projects, bots, routines, artifacts, media, files

    /// The one section this pill shows; nil for All, which shows every section.
    public var section: LibrarySection? {
        switch self {
        case .all: nil
        case .chats, .projects, .bots, .routines: .chats
        case .artifacts: .artifacts
        case .media: .media
        case .files: .files
        }
    }

    public func shows(_ section: LibrarySection) -> Bool {
        self.section.map { $0 == section } ?? true
    }

    /// The pills offered: Projects with projects, Bots and the kinds with Bot Mode or something
    /// already found (Library's own reads need it, its index may not).
    public static func offered(hasProjects: Bool, hasBotMode: Bool) -> [LibraryScope] {
        allCases.filter { scope in
            switch scope {
            case .projects: hasProjects
            case .bots: hasBotMode
            default: true
            }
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
            let fields = [item.title, item.chatTitle ?? "", item.format, item.kind == .artifact || item.isWeb ? "" : item.ref]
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

    /// What browse shows of each section: a row of pictures, a few of the rest.
    public static func browseLimit(_ section: LibrarySection) -> Int {
        section == .media ? 6 : 4
    }

    static func newestFirst(_ items: [LibraryEntry]) -> [LibraryEntry] {
        items.sorted { ($0.at ?? .distantPast) > ($1.at ?? .distantPast) }
    }
}
