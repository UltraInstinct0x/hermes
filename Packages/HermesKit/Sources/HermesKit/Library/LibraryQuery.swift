import Foundation
import HermesPush

public enum LibraryViewLayout: String, CaseIterable, Sendable {
    case grid, list
}

public enum LibraryFileCategory: String, CaseIterable, Sendable {
    case code, documents, markdown, data, archives, other

    public static func category(for format: String) -> LibraryFileCategory {
        switch format.lowercased() {
        case "pdf", "doc", "docx", "rtf", "txt", "pages": .documents
        case "md", "markdown": .markdown
        case "swift", "py", "js", "ts", "tsx", "jsx", "rs", "go", "c", "cpp", "h", "m", "mm",
             "java", "kt", "rb", "sh", "bash", "zsh", "html", "htm", "css", "sql", "xml": .code
        case "json", "yaml", "yml", "toml", "csv", "tsv", "xls", "xlsx": .data
        case "zip", "tar", "gz", "tgz", "7z", "rar", "dmg": .archives
        default: .other
        }
    }
}

public enum LibraryPreviewSource: Equatable, Sendable {
    case web(svg: Bool), pdf, text(separator: Character?), link(URL)

    public init?(item: LibraryEntry) {
        switch item.kind {
        case .artifact:
            self = switch item.format {
            case "html": .web(svg: false)
            case "svg": .web(svg: true)
            default: .text(separator: nil)
            }
        case .file:
            guard item.isAbsolutePath, !item.ref.hasPrefix("//"),
                  !item.ref.split(separator: "/").contains(where: { $0.hasPrefix(".") }) else { return nil }
            switch item.format.lowercased() {
            case "html", "htm": self = .web(svg: false)
            case "svg": self = .web(svg: true)
            case "pdf": self = .pdf
            case "csv": self = .text(separator: ",")
            case "tsv": self = .text(separator: "\t")
            case "txt", "md", "markdown", "json", "yaml", "yml", "toml": self = .text(separator: nil)
            case let format where LibraryFileCategory.category(for: format) == .code: self = .text(separator: nil)
            default: return nil
            }
        case .link:
            guard let url = URL(string: item.ref), WebLink.isWeb(url) else { return nil }
            self = .link(url)
        case .picture, .video:
            return nil
        }
    }

    public var maxBytes: Int {
        switch self {
        case .web, .pdf: 2 * 1024 * 1024
        case .text, .link: 512 * 1024
        }
    }

    public static func excerpt(_ text: String) -> [String] {
        let content = text.trimmingCharacters(in: CharacterSet(charactersIn: "\r\n"))
        guard content.contains(where: { !$0.isWhitespace }), !content.utf8.prefix(4096).contains(0) else { return [] }
        return content.split(maxSplits: 12, omittingEmptySubsequences: false, whereSeparator: \.isNewline)
            .prefix(12).map { VisibleText.of(String($0.prefix(96))) }
    }

    public static func tableRows(_ text: String, separator: Character, maxRows: Int = 12, maxColumns: Int = 5) -> [[String]] {
        let content = text.trimmingCharacters(in: CharacterSet(charactersIn: "\r\n"))
        guard maxRows > 0, maxColumns > 0, !content.isEmpty,
              !content.utf8.prefix(4096).contains(0) else { return [] }
        if separator == "\t" {
            return content.split(maxSplits: maxRows, omittingEmptySubsequences: false, whereSeparator: \.isNewline)
                .prefix(maxRows).map { row in
                    row.split(separator: "\t", maxSplits: maxColumns, omittingEmptySubsequences: false)
                        .prefix(maxColumns).map { VisibleText.of(String($0.prefix(96))) }
                }
        }
        guard separator == "," else { return [] }
        var remaining = content[...]
        var rows: [[String]] = []
        var row: [String] = []
        var field = ""
        var quoted = false
        var fieldStarted = false
        func finishField() {
            if row.count < maxColumns {
                row.append(VisibleText.of(field))
            }
            field = ""
            fieldStarted = false
        }
        while let character = remaining.popFirst() {
            if quoted {
                if character == "\"" {
                    if remaining.first == "\"" {
                        _ = remaining.popFirst()
                    } else {
                        quoted = false
                        continue
                    }
                }
            } else if character == "," {
                finishField()
                continue
            } else if character.isNewline {
                finishField()
                rows.append(row)
                if rows.count == maxRows { return rows }
                row.removeAll(keepingCapacity: true)
                continue
            } else if character == "\"", !fieldStarted {
                fieldStarted = true
                quoted = true
                continue
            }
            fieldStarted = true
            if row.count < maxColumns, field.count < 96 { field.append(character) }
        }
        if !quoted {
            finishField()
            rows.append(row)
        }
        return rows
    }
}

extension BackendClient {
    /// Check access through the normal download route before streaming a preview into memory.
    /// Falls back to a bounded streaming GET if the gateway or proxy refuses HEAD (405/501)
    /// or omits Content-Length (chunked encoding).
    public func libraryPreviewData(_ path: String, profile: String, maxBytes: Int) async throws -> Data? {
        guard maxBytes > 0 else { return nil }
        let query = [URLQueryItem(name: "path", value: path), URLQueryItem(name: "profile", value: profile)]
        var knownLength: Int?
        do {
            let (_, head) = try await restResponse("api/fs/download", method: "HEAD", query: query)
            if let length = head.value(forHTTPHeaderField: "Content-Length").flatMap(Int.init) {
                guard length > 0, length <= maxBytes else { return nil }
                knownLength = length
            }
        } catch Failure.http(405, _), Failure.http(501, _) {
            // Some gateways/proxies only expose GET on /api/fs/download; fall through to bounded GET.
        }
        try Task.checkCancellation()
        var url = baseURL.appending(path: "api/fs/download")
        url.append(queryItems: query)
        var request = URLRequest(url: url)
        for (name, value) in authorizationHeaders() { request.setValue(value, forHTTPHeaderField: name) }
        let (bytes, response) = try await streamBytes(for: GatewayAccessRegistry.shared.prepared(request))
        defer { bytes.task.cancel() }
        guard let http = response as? HTTPURLResponse, http.statusCode == 200,
              http.expectedContentLength <= maxBytes else { return nil }
        var data = Data()
        let reserve = knownLength ?? (http.expectedContentLength > 0 ? Int(http.expectedContentLength) : 0)
        if reserve > 0 { data.reserveCapacity(min(reserve, maxBytes)) }
        for try await byte in bytes {
            guard data.count < maxBytes else { return nil }
            data.append(byte)
        }
        return data.isEmpty ? nil : data
    }
}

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

    public static func fileCategories(in items: [LibraryEntry]) -> [LibraryFileCategory] {
        let present = Set(items.lazy.filter { $0.kind == .file }.map { LibraryFileCategory.category(for: $0.format) })
        return LibraryFileCategory.allCases.filter(present.contains)
    }

    public static func files(in category: LibraryFileCategory?, from items: [LibraryEntry]) -> [LibraryEntry] {
        newestFirst(items.filter { item in
            item.kind == .file && (category == nil || category == LibraryFileCategory.category(for: item.format))
        })
    }

    public static func linkHosts(in items: [LibraryEntry]) -> [String] {
        var seen = Set<String>()
        return links(forHost: nil, from: items).compactMap { item in
            let host = item.format
            return !host.isEmpty && seen.insert(host).inserted ? host : nil
        }
    }

    public static func links(forHost host: String?, from items: [LibraryEntry]) -> [LibraryEntry] {
        newestFirst(items.filter { $0.kind == .link && (host == nil || host == $0.format) })
    }

    /// What browse shows of each section: one row of three tiles, three rows of the rest.
    public static func browseLimit(_: LibrarySection) -> Int {
        3
    }

    public static func browseLimit(_ section: LibrarySection, layout: LibraryViewLayout) -> Int {
        switch (layout, section) {
        case (.grid, .artifacts), (.grid, .files), (.grid, .links): 4
        default: browseLimit(section)
        }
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
