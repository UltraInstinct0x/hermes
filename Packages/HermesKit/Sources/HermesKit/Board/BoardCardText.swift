import Foundation

/// A card's description as the card screen reads it. Cards written by Hermes and by agents mark
/// their parts with an upper-case line ("OBJECTIVE", "DONE WHEN (fixtures, tests green)"), which
/// read as one wall of text when shown as typed (2026-12-16). This turns those lines into Markdown
/// headings and finds the part worth showing first, without changing a word of the card.
public enum BoardCardText {
    /// One part of a description: its heading (nil before the first heading) and its text.
    public struct Section: Equatable, Sendable {
        public var heading: String?
        /// What followed the upper-case words on the heading line, such as "(check first)".
        public var note: String?
        public var text: String
    }

    /// The description in parts. A description with no upper-case headings is one part.
    public static func sections(_ body: String) -> [Section] {
        var sections: [Section] = []
        var current = Section(heading: nil, note: nil, text: "")
        for line in body.components(separatedBy: .newlines) {
            if let found = heading(in: line) {
                if current.heading != nil || !current.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    sections.append(trimmed(current))
                }
                current = Section(heading: found.title, note: found.note, text: found.text ?? "")
            } else {
                current.text += current.text.isEmpty ? line : "\n" + line
            }
        }
        if current.heading != nil || !current.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            sections.append(trimmed(current))
        }
        return sections
    }

    /// The whole description as Markdown: each upper-case heading becomes a bold heading line
    /// in sentence case, its note in italics, and the text under it as it was.
    public static func markdown(_ body: String) -> String {
        sections(body).map { section in
            var parts: [String] = []
            if let heading = section.heading {
                parts.append(section.note.map { "**\(heading)** · _\($0)_" } ?? "**\(heading)**")
            }
            if !section.text.isEmpty { parts.append(section.text) }
            return parts.joined(separator: "\n")
        }
        .joined(separator: "\n\n")
    }

    /// What to show before the rest: the objective or goal part when there is one, else the
    /// first part's text, else nil.
    public static func lead(_ body: String) -> String? {
        let all = sections(body)
        let objective = all.first { section in
            guard let heading = section.heading?.lowercased() else { return false }
            return ["objective", "goal", "goal and success criteria"].contains(heading)
        }
        let text = (objective ?? all.first(where: { !$0.text.isEmpty }))?.text
        guard let text, !text.isEmpty else { return nil }
        return text
    }

    /// Whether there is more to the description than its lead.
    public static func hasMore(_ body: String) -> Bool {
        let all = sections(body)
        return all.count > 1 || (all.first?.heading != nil)
    }

    /// A heading line, read three ways:
    /// - "OBJECTIVE" → Objective.
    /// - "DONE WHEN (fixtures, tests green)" → Done when, with the parenthesis as its note.
    /// - "SPEC docs/neo-autonomy.md §3" → Spec, with the rest as the first line of its text.
    /// The upper-case words need four letters or more between them, so "PR #124 is open" and
    /// "OK" stay text.
    static func heading(in line: String) -> (title: String, note: String?, text: String?)? {
        let text = line.trimmingCharacters(in: .whitespaces)
        guard !text.isEmpty else { return nil }
        // The leading upper-case words, up to the first word with a lower-case letter or a mark.
        var capsWords: [Substring] = []
        var restStart = text.endIndex
        for word in text.split(separator: " ", omittingEmptySubsequences: false) {
            let letters = word.filter(\.isLetter)
            let plain = word.allSatisfy { $0.isLetter || $0.isNumber || "/&-".contains($0) }
            if plain, !letters.isEmpty, letters.allSatisfy(\.isUppercase) {
                capsWords.append(word)
                continue
            }
            restStart = word.startIndex
            break
        }
        let capsLetters = capsWords.joined().filter(\.isLetter).count
        guard capsLetters >= 4, capsWords.contains(where: { $0.filter(\.isLetter).count >= 3 }) else { return nil }
        let words = capsWords.joined(separator: " ")
        let title = words.lowercased().prefix(1).uppercased() + words.lowercased().dropFirst()
        var rest = restStart < text.endIndex ? String(text[restStart...]).trimmingCharacters(in: .whitespaces) : ""
        guard !rest.isEmpty else { return (title, nil, nil) }
        // A parenthesis right after the heading is its note; what follows it is text.
        if rest.hasPrefix("("), let close = rest.firstIndex(of: ")") {
            let note = String(rest[rest.index(after: rest.startIndex)..<close])
            rest = leadingMarksDropped(String(rest[rest.index(after: close)...]))
            return (title, note.isEmpty ? nil : note, rest.isEmpty ? nil : rest)
        }
        rest = leadingMarksDropped(rest)
        return (title, nil, rest.isEmpty ? nil : rest)
    }

    /// "). This adds …" → "This adds …": the marks between a heading and its text, not the text's own.
    private static func leadingMarksDropped(_ text: String) -> String {
        String(text.drop { " .:".contains($0) })
    }

    private static func trimmed(_ section: Section) -> Section {
        var section = section
        section.text = section.text.trimmingCharacters(in: .whitespacesAndNewlines)
        return section
    }
}
