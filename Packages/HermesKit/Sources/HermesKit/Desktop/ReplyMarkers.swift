import Foundation

/// What Hermes's desktop platform hint teaches a Bot to write in a reply, now that a Bot Chat opens as
/// the desktop (`agent/prompt_builder.py`, "desktop"; `docs/neo-desktop-surface.md` §2):
///
/// - `MEDIA:/path` on a line of its own hands over a file kept on the gateway. Audio is drawn as a
///   listen strip before the words (`AgentAudio`); anything else is a file card where the line was.
/// - `::preview{file="page.html"}` on a line of its own shows a page the Bot wrote, relative to the
///   chat's folder or a whole path: a preview card where the line was.
///
/// Lines in code blocks are examples and stay text, as `AgentAudio` and `LibraryScanner` treat them.
/// Hermes Desktop also finds a `MEDIA:` tag inside a sentence (`apps/desktop/src/lib/chat-messages/
/// parts.ts`); here only whole lines are, as the hint writes them and the TUI reads them.
public enum ReplyMarker: Hashable, Sendable {
    case file(ReplyFile)
    case preview(ReplyFile)

    public var file: ReplyFile {
        switch self {
        case .file(let file), .preview(let file): file
        }
    }
}

/// A file a reply hands over or previews: a gateway path, absolute or home (`~/`), or for a preview
/// one relative to the chat's folder.
public struct ReplyFile: Hashable, Sendable, Identifiable {
    public enum Kind: String, Sendable {
        case picture, video, page, pdf, other
    }

    public let path: String

    public init(path: String) {
        self.path = path
    }

    public var id: String { path }

    /// "launch-plan.pdf".
    public var name: String { ProjectPath.lastComponent(path) }

    /// "pdf", lowercased; empty without one.
    public var fileExtension: String { (name as NSString).pathExtension.lowercased() }

    /// Where it opens: pictures and videos in the File tab as media (`docs/inspector.md` §2.8), a page,
    /// PDF or SVG in the Preview, which draws them as a browser would (§2.4), and anything else as text
    /// in the File tab. Hermes Desktop's preview pane draws the same kinds (`lib/preview-file-target.ts`).
    public var kind: Kind {
        if let media = MediaFileType(path: path) { return media.kind == .video ? .video : .picture }
        switch fileExtension {
        case "html", "htm", "xhtml", "svg": return .page
        case "pdf": return .pdf
        default: return .other
        }
    }

    /// Whether it opens in the Preview rather than a File tab.
    public var opensInPreview: Bool { kind == .page || kind == .pdf }

    /// A whole path: one to read straight from the gateway. A relative one is in the chat's folder.
    public var isAbsolute: Bool { path.hasPrefix("/") || path.hasPrefix("~/") }
}

/// A reply split at its marker lines: Markdown between them, a marker where each was.
public enum ReplyMarkerSegment: Hashable, Sendable {
    case markdown(String)
    case marker(ReplyMarker)
}

public enum ReplyMarkers {
    /// Whether `text` may hold a marker line: asked of every reply drawn, so a scan of its bytes first.
    public static func mayHaveMarkers(_ text: String) -> Bool {
        text.containsBytes("MEDIA:") || text.containsBytes("::preview{")
    }

    /// The reply in order, each marker line becoming its card. While the reply streams, a last line
    /// that could still become a marker is held back, so a path never shows half-written.
    public static func split(_ text: String, streaming: Bool = false) -> [ReplyMarkerSegment] {
        guard mayHaveMarkers(text) || (streaming && endsInPossibleMarker(text)) else { return [.markdown(text)] }
        var lines = text.split(separator: "\n", omittingEmptySubsequences: false)
        if streaming, !text.hasSuffix("\n"), let last = lines.last, couldBecomeMarker(last) { lines.removeLast() }
        var segments: [ReplyMarkerSegment] = []
        var prose: [Substring] = []
        var seen = Set<ReplyMarker>()
        func flush() {
            let joined = prose.joined(separator: "\n").trimmingCharacters(in: .newlines)
            if !joined.trimmingCharacters(in: .whitespaces).isEmpty { segments.append(.markdown(joined)) }
            prose.removeAll()
        }
        for (line, inCode) in withFences(lines) {
            guard !inCode, let marker = marker(in: line) else {
                prose.append(line)
                continue
            }
            // The same file twice shows once, as Hermes Desktop delivers it once.
            guard seen.insert(marker).inserted else { continue }
            flush()
            segments.append(.marker(marker))
        }
        flush()
        return segments.isEmpty ? [.markdown("")] : segments
    }

    /// Whether the reply draws a card anywhere.
    public static func hasMarkers(_ text: String, streaming: Bool = false) -> Bool {
        // A first marker still arriving is held back here too, so its path never shows half-written.
        if streaming, endsInPossibleMarker(text) { return true }
        guard mayHaveMarkers(text) else { return false }
        return split(text, streaming: streaming).contains { if case .marker = $0 { true } else { false } }
    }

    /// The markers of a reply, in order, each once.
    public static func markers(in text: String) -> [ReplyMarker] {
        split(text).compactMap { if case .marker(let marker) = $0 { marker } else { nil } }
    }

    /// The reply as words, each marker line as the file's name: what Copy, Read Aloud, the chat list
    /// and a notification take, and how a step's narration shows one.
    public static func readable(_ text: String) -> String {
        guard mayHaveMarkers(text) else { return text }
        var lines: [String] = []
        let all = text.split(separator: "\n", omittingEmptySubsequences: false)
        for (line, inCode) in withFences(all) {
            if !inCode, let marker = marker(in: line) {
                switch marker {
                case .file(let file): lines.append(String(localized: "Attachment: \(file.name)"))
                case .preview(let file): lines.append(String(localized: "Preview: \(file.name)"))
                }
            } else {
                lines.append(String(line))
            }
        }
        return lines.joined(separator: "\n")
    }

    /// The marker a whole line is, if any.
    public static func marker(in line: Substring) -> ReplyMarker? {
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        if let path = mediaPath(trimmed) { return .file(ReplyFile(path: path)) }
        if let path = previewPath(trimmed) { return .preview(ReplyFile(path: path)) }
        return nil
    }

    /// The path of a `MEDIA:` line: quotes and backticks around the tag or the path removed, and a
    /// sentence's full stop after a bare path (`parts.ts`). Only a gateway file: an absolute or home
    /// path with a file name, or a local `file:` URL (`GatewayFileLink`).
    static func mediaPath(_ line: String) -> String? {
        let quotes = CharacterSet(charactersIn: "`\"'*_")
        let bare = line.trimmingCharacters(in: quotes)
        guard bare.hasPrefix("MEDIA:") else { return nil }
        let value = bare.dropFirst("MEDIA:".count).trimmingCharacters(in: .whitespaces)
        let quoted = value.first.map { "`\"'".contains($0) } ?? false
        var path = value.trimmingCharacters(in: quotes)
        if !quoted { path = path.trimmingCharacters(in: CharacterSet(charactersIn: ".,;:!?")) }
        return GatewayFileLink.path(fromLink: path)
    }

    /// The file of a `::preview{…}` line (Hermes Desktop's directive grammar,
    /// `lib/transcript-directives.ts`: `key="v"` or `key='v'`, keys in any case). A whole path, or one
    /// relative to the chat's folder that never climbs out of it and names a file with an extension.
    static func previewPath(_ line: String) -> String? {
        guard line.hasPrefix("::preview{"), line.hasSuffix("}"), line.count <= 2_048 + 11 else { return nil }
        let body = line.dropFirst("::preview{".count).dropLast()
        let attribute = /(?i)\bfile\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s}]+))/
        guard let match = body.firstMatch(of: attribute) else { return nil }
        let raw = String(match.1 ?? match.2 ?? match.3 ?? "").trimmingCharacters(in: .whitespaces)
        if let path = GatewayFileLink.path(fromLink: raw) { return path }
        guard !raw.hasPrefix("/"), !raw.hasPrefix("~"), !raw.split(separator: "/").contains(".."),
              let name = raw.split(separator: "/").last, name.wholeMatch(of: /[^.].*\.[A-Za-z0-9]{1,10}/) != nil else { return nil }
        return raw.hasPrefix("./") ? String(raw.dropFirst(2)) : raw
    }

    /// Whether the reply's last line, still arriving, may turn out to be a marker.
    private static func endsInPossibleMarker(_ text: String) -> Bool {
        guard !text.hasSuffix("\n") else { return false }
        let start = text.lastIndex(of: "\n").map { text.index(after: $0) } ?? text.startIndex
        return couldBecomeMarker(text[start...])
    }

    /// A last line still arriving that may turn out to be a marker.
    private static func couldBecomeMarker(_ line: Substring) -> Bool {
        let trimmed = line.trimmingCharacters(in: CharacterSet.whitespaces.union(CharacterSet(charactersIn: "`\"'*_")))
        guard !trimmed.isEmpty else { return false }
        return trimmed.hasPrefix("MEDIA:") || "MEDIA:".hasPrefix(trimmed)
            || trimmed.hasPrefix("::preview{") || "::preview{".hasPrefix(trimmed)
    }

    /// Each line with whether it sits inside a fenced code block (``` or ~~~, three or more).
    private static func withFences(_ lines: [Substring]) -> [(Substring, Bool)] {
        var fence: (marker: Character, length: Int)?
        return lines.map { line in
            let stripped = line.drop { $0 == " " }
            if let open = fence {
                let run = stripped.prefix { $0 == open.marker }
                if run.count >= open.length, stripped.dropFirst(run.count).allSatisfy(\.isWhitespace) { fence = nil }
                return (line, true)
            }
            if let first = stripped.first, first == "`" || first == "~" {
                let run = stripped.prefix { $0 == first }
                if run.count >= 3 {
                    fence = (first, run.count)
                    return (line, true)
                }
            }
            return (line, false)
        }
    }
}
