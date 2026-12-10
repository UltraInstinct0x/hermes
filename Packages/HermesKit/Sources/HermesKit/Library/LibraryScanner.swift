import Foundation

/// Finds what a chat produced in its stored rows (`docs/neo-library.md` §2), by the rules the
/// transcript already draws them with, so Library lists exactly what a chat shows:
///
/// - **Artifacts:** fenced blocks of Hermes's replies that `ArtifactDetector` lifts into a card,
///   with their versions (`Artifact.collect`).
/// - **Files, pictures and videos:** gateway paths a reply links, writes as inline code or as a
///   bare path (`GatewayFileLink`), hands over as `MEDIA:<path>` or previews with
///   `::preview{file=…}` (the desktop platform's forms, `agent/prompt_builder.py`), outside code
///   blocks; a picture or video by its extension (`MediaFileType`).
/// - **The person's attachments** ("from: you"): `@file:<path>` references, inlined files and PDFs
///   their messages carried (`AttachedFiles`).
/// - **Links:** web addresses a reply links or writes out (http and https only).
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
        var links: [String: LibraryEntry] = [:]
        func item(_ kind: LibraryEntry.Kind, title: String, format: String, ref: String, versions: Int = 1, at: Date?,
                  fromPerson: Bool = false) -> LibraryEntry {
            LibraryEntry(kind: kind, title: title, format: format, ref: ref, versions: versions, sessionID: sessionID,
                        profile: profile, chatTitle: chatTitle, at: at, fromPerson: fromPerson)
        }
        func keep(_ found: LibraryEntry, in table: inout [String: LibraryEntry]) {
            if let existing = table[found.ref], (existing.at ?? .distantPast) >= (found.at ?? .distantPast) { return }
            table[found.ref] = found
        }
        func keepFile(_ path: String, at: Date?, fromPerson: Bool) {
            let name = ProjectPath.lastComponent(path)
            let format = fileExtension(name)
            if let type = MediaFileType(path: path) {
                keep(item(type.kind == .video ? .video : .picture, title: name, format: format, ref: path, at: at,
                          fromPerson: fromPerson), in: &media)
            } else {
                keep(item(.file, title: name, format: format, ref: path, at: at, fromPerson: fromPerson), in: &files)
            }
        }

        for (index, message) in messages.enumerated() where message.displayKind != "hidden" {
            switch message.role {
            case "assistant":
                let text = message.content.text
                guard !text.isEmpty else { continue }
                replies.append((turnID: message.id.map(String.init) ?? "row\(index)", text: text, at: message.timestamp))
                for path in filePaths(in: text) {
                    keepFile(path, at: message.timestamp, fromPerson: false)
                }
                for link in webLinks(in: text) {
                    keep(item(.link, title: link.title, format: link.host, ref: link.url, at: message.timestamp), in: &links)
                }
            case "user":
                let text = message.content.text
                guard !text.isEmpty else { continue }
                let attached = attachments(in: text)
                for path in attached.paths {
                    keepFile(path, at: message.timestamp, fromPerson: true)
                }
                for name in attached.names {
                    keep(item(.file, title: name, format: fileExtension(name), ref: "attached:" + name, at: message.timestamp,
                              fromPerson: true), in: &files)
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
            case .code: LibraryFormat.artifactFormat(language: detection.language)
            }
            return item(.artifact, title: detection.title, format: format, ref: artifact.slug, versions: artifact.versions.count,
                        at: artifact.latest.at)
        }
        return artifacts + media.values.sorted(by: newestFirst) + files.values.sorted(by: newestFirst)
            + links.values.sorted(by: newestFirst)
    }

    private static func newestFirst(_ a: LibraryEntry, _ b: LibraryEntry) -> Bool {
        (a.at ?? .distantPast) > (b.at ?? .distantPast)
    }

    // MARK: Files a reply names

    /// Gateway file paths a reply names, in order, each once: links, inline code, `MEDIA:<path>`
    /// lines, `::preview{file=…}`, and bare absolute or home paths in its prose. Code blocks are
    /// skipped: a path inside one is an example, not a file the reply points at.
    static func filePaths(in text: String) -> [String] {
        let markdownLink = /\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"]*")?\s*\)/
        let inlineCode = /`([^`\n]+)`/
        let mediaLine = /^\s*MEDIA:\s*(\S.*?)\s*$/
        let preview = /::preview\{[^}]*?\bfile\s*=\s*"?([^"}\s]+)"?[^}]*\}/
        // A path standing in prose: after a space or the line's start (never inside an address).
        let barePath = /(?:^|[\s(\[])((?:~|)\/[A-Za-z0-9_][^\s`'"<>()\[\]{}]*)/
        var found: [String] = []
        func add(_ path: String?) {
            guard let path, !found.contains(path) else { return }
            found.append(path)
        }
        for line in proseLines(text) {
            if let match = line.wholeMatch(of: mediaLine) {
                add(GatewayFileLink.path(fromCode: String(match.1).trimmingCharacters(in: CharacterSet(charactersIn: "`\"'"))))
                continue
            }
            for match in line.matches(of: markdownLink) { add(GatewayFileLink.path(fromLink: String(match.1))) }
            for match in line.matches(of: inlineCode) { add(GatewayFileLink.path(fromCode: String(match.1))) }
            for match in line.matches(of: preview) { add(previewPath(String(match.1))) }
            let unlinked = line.replacing(markdownLink, with: " ").replacing(inlineCode, with: " ")
            for match in unlinked.matches(of: barePath) {
                let path = String(match.1).trimmingCharacters(in: CharacterSet(charactersIn: ".,;:!?"))
                add(GatewayFileLink.path(fromCode: path))
            }
        }
        return found
    }

    /// A preview's file: a gateway path, or one relative to the chat's folder (a name with an
    /// extension, never climbing out of it).
    private static func previewPath(_ raw: String) -> String? {
        if let path = GatewayFileLink.path(fromCode: raw) { return path }
        guard !raw.hasPrefix("/"), !raw.split(separator: "/").contains(".."),
              let name = raw.split(separator: "/").last, name.wholeMatch(of: /[^.].*\.[A-Za-z0-9]{1,10}/) != nil else { return nil }
        return raw
    }

    // MARK: Links a reply gives

    struct WebLinkFound: Equatable {
        var url: String
        var title: String
        var host: String
    }

    /// Web addresses a reply links (`[words](https://…)`) or writes out, outside code, each once.
    static func webLinks(in text: String) -> [WebLinkFound] {
        let markdownLink = /\[([^\]\n]{1,200})\]\(\s*<?(https?:\/\/[^)\s>]+)>?(?:\s+"[^"]*")?\s*\)/
        let inlineCode = /`[^`\n]+`/
        let bare = /https?:\/\/[^\s<>()\[\]`"']+/
        var found: [WebLinkFound] = []
        func add(_ address: String, title: String?) {
            let address = address.trimmingCharacters(in: CharacterSet(charactersIn: ".,;:!?"))
            guard !found.contains(where: { $0.url == address }), let url = URL(string: address), WebLink.isWeb(url),
                  let host = url.host() else { return }
            let words = title?.trimmingCharacters(in: .whitespaces) ?? ""
            let shown = words.isEmpty || words == address ? host + (url.path().count > 1 ? url.path() : "") : words
            found.append(WebLinkFound(url: address, title: String(shown.prefix(140)), host: host.lowercased()))
        }
        for line in proseLines(text) {
            let line = line.replacing(inlineCode, with: " ")
            for match in line.matches(of: markdownLink) { add(String(match.2), title: String(match.1)) }
            for match in line.replacing(markdownLink, with: " ").matches(of: bare) { add(String(match.0), title: nil) }
        }
        return found
    }

    // MARK: The person's attachments

    /// The files a message of the person's carried: `@file:` paths (as `file.attach` adds them),
    /// and the names of files inlined or sent as PDF pages, which have no path to open.
    static func attachments(in text: String) -> (paths: [String], names: [String]) {
        let reference = /@file:("[^"]+"|'[^']+'|\S+)/
        var paths: [String] = []
        for match in text.matches(of: reference) {
            let raw = String(match.1).trimmingCharacters(in: CharacterSet(charactersIn: "\"'`"))
            if let path = GatewayFileLink.path(fromCode: raw), !paths.contains(path) { paths.append(path) }
        }
        let pathNames = Set(paths.map(ProjectPath.lastComponent))
        var names: [String] = []
        for name in AttachedFiles.extract(from: text).names where !pathNames.contains(name) && !names.contains(name) {
            names.append(name)
        }
        return (paths, names)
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
