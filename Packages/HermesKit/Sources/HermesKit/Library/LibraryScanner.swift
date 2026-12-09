import Foundation

/// Finds what a chat produced in its stored rows (`docs/neo-library.md` §2), by the rules the
/// transcript already draws them with, so Library lists exactly what a chat shows:
///
/// - **Artifacts:** fenced blocks of Hermes's replies that `ArtifactDetector` lifts into a card,
///   with their versions (`Artifact.collect`).
/// - **Files, pictures and videos:** gateway paths a reply links or writes as inline code
///   (`GatewayFileLink`), outside code blocks; a picture or video by its extension
///   (`MediaFileType`).
/// - **Media cards:** the pictures and videos of a `widget` tool row whose payload reads as a media
///   widget (`WidgetReader`). A private widget, or one that falls back to text, adds nothing: its
///   description is its title, which stays sealed (`docs/widgets.md` §8).
///
/// Only titles, kinds, addresses and dates come out; no message text is kept.
public enum LibraryScanner {
    public static func items(in messages: [SessionMessage], sessionID: String, profile: String, chatTitle: String?) -> [LibraryEntry] {
        var replies: [(turnID: String, text: String, at: Date?)] = []
        var files: [String: LibraryEntry] = [:]
        var media: [String: LibraryEntry] = [:]
        func item(_ kind: LibraryEntry.Kind, title: String, format: String, ref: String, versions: Int = 1, at: Date?) -> LibraryEntry {
            LibraryEntry(kind: kind, title: title, format: format, ref: ref, versions: versions, sessionID: sessionID,
                        profile: profile, chatTitle: chatTitle, at: at)
        }
        func keep(_ found: LibraryEntry, in table: inout [String: LibraryEntry]) {
            if let existing = table[found.ref], (existing.at ?? .distantPast) >= (found.at ?? .distantPast) { return }
            table[found.ref] = found
        }

        for (index, message) in messages.enumerated() where message.displayKind != "hidden" {
            switch message.role {
            case "assistant":
                let text = message.content.text
                guard !text.isEmpty else { continue }
                replies.append((turnID: message.id.map(String.init) ?? "row\(index)", text: text, at: message.timestamp))
                for path in filePaths(in: text) {
                    let name = ProjectPath.lastComponent(path)
                    let format = fileExtension(name)
                    if let type = MediaFileType(path: path) {
                        keep(item(type.kind == .video ? .video : .picture, title: name, format: format, ref: path, at: message.timestamp), in: &media)
                    } else {
                        keep(item(.file, title: name, format: format, ref: path, at: message.timestamp), in: &files)
                    }
                }
            case "tool" where message.toolName == WidgetToolResult.widgetTool:
                for found in mediaCardItems(message.content.text) {
                    keep(item(found.kind, title: found.title, format: found.format, ref: found.ref, at: message.timestamp), in: &media)
                }
            default:
                continue
            }
        }

        let artifacts = Artifact.collect(from: replies).map { artifact in
            let detection = artifact.detection
            let format = switch detection.kind {
            case .html, .svg: detection.kind.rawValue
            case .code: detection.language.isEmpty ? "code" : detection.language
            }
            return item(.artifact, title: detection.title, format: format, ref: artifact.slug, versions: artifact.versions.count,
                        at: artifact.latest.at)
        }
        return artifacts + media.values.sorted(by: newestFirst) + files.values.sorted(by: newestFirst)
    }

    private static func newestFirst(_ a: LibraryEntry, _ b: LibraryEntry) -> Bool {
        (a.at ?? .distantPast) > (b.at ?? .distantPast)
    }

    // MARK: Files a reply names

    /// Gateway file paths a reply links or writes as inline code, in order, each once. Code blocks
    /// are skipped: a path inside one is an example, not a file the reply points at.
    static func filePaths(in text: String) -> [String] {
        let markdownLink = /\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"]*")?\s*\)/
        let inlineCode = /`([^`\n]+)`/
        var found: [String] = []
        func add(_ path: String?) {
            guard let path, !found.contains(path) else { return }
            found.append(path)
        }
        for line in proseLines(text) {
            for match in line.matches(of: markdownLink) { add(GatewayFileLink.path(fromLink: String(match.1))) }
            for match in line.matches(of: inlineCode) { add(GatewayFileLink.path(fromCode: String(match.1))) }
        }
        return found
    }

    /// The reply's lines outside fenced code blocks (``` or ~~~, three or more).
    private static func proseLines(_ text: String) -> [Substring] {
        var lines: [Substring] = []
        var fence: (marker: Character, length: Int)?
        for line in text.split(separator: "\n", omittingEmptySubsequences: false) {
            let stripped = line.drop { $0 == " " }
            if let open = fence {
                let run = stripped.prefix { $0 == open.marker }
                if run.count >= open.length, stripped.dropFirst(run.count).allSatisfy(\.isWhitespace) { fence = nil }
                continue
            }
            if let first = stripped.first, first == "`" || first == "~" {
                let run = stripped.prefix { $0 == first }
                if run.count >= 3 {
                    fence = (first, run.count)
                    continue
                }
            }
            lines.append(line)
        }
        return lines
    }

    private static func fileExtension(_ name: String) -> String {
        guard let dot = name.lastIndex(of: "."), dot != name.startIndex else { return "" }
        return name[name.index(after: dot)...].lowercased()
    }

    // MARK: Media cards

    struct MediaFound: Equatable {
        var kind: LibraryEntry.Kind
        var title: String
        var format: String
        var ref: String
    }

    /// The pictures and videos of a `widget` tool row's media card. Audio has no viewer outside its
    /// card yet, and an address that is neither the gateway's (`hermes-file:`) nor https is left out.
    static func mediaCardItems(_ row: String) -> [MediaFound] {
        guard let json = WidgetToolResult.payload(fromText: row),
              case .ready(let payload) = WidgetReader.read(json), !payload.isPrivate,
              case .media(let widget) = payload.content else { return [] }
        return widget.items.compactMap { entry in
            let media = entry.media
            let kind: LibraryEntry.Kind
            switch media.kind {
            case .image: kind = .picture
            case .video: kind = .video
            case .audio: return nil
            }
            let title = String(media.alt.trimmingCharacters(in: .whitespacesAndNewlines).prefix(140))
            if let path = WidgetFile.path(media.src) {
                return MediaFound(kind: kind, title: title.isEmpty ? ProjectPath.lastComponent(path) : title,
                                  format: fileExtension(ProjectPath.lastComponent(path)), ref: path)
            }
            guard let url = URL(string: media.src), url.scheme?.lowercased() == "https", WebLink.isWeb(url) else { return nil }
            return MediaFound(kind: kind, title: title.isEmpty ? (url.host() ?? media.src) : title,
                              format: fileExtension(url.lastPathComponent), ref: media.src)
        }
    }
}
