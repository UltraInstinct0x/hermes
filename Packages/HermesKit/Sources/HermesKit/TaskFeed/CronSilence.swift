import Foundation

/// Whether a routine run chose to say nothing, by the rule Hermes's scheduler uses to hold back its
/// delivery (`docs/neo-tasks.md` §3): `_is_cron_silence_response` in `cron/scheduler.py`, which is
/// `is_autonomous_silence_response` in `gateway/response_filters.py` at the pinned hermes-agent.
///
/// It is looser than a chat's rule (``BotMentions/isSilenceMarker(_:)``): a marker on its own first
/// or last line counts, a reply that opens with the bracketed marker counts ("[SILENT] nothing new"),
/// code formatting around the marker is peeled, and a damaged `[SILENT]` (`[SLENT]`, a cut-off `[`)
/// still counts. A marker inside a sentence is a real reply.
public enum CronSilence {
    /// `LIVE_GATEWAY_SILENT_MARKERS`, the drifted `[审核]` label included.
    static let markers: Set<String> = [
        "[SILENT]", "SILENT", "NO_REPLY", "NO REPLY", "[静默]", "静默", "[沉默]", "沉默", "[审核]", "审核",
    ]
    /// The bracketed markers, which alone open a reply that is still silence.
    static let bracketedMarkers = markers.filter { $0.hasPrefix("[") }.sorted()
    /// Longer than any marker could plausibly be (`_MARKER_LENGTH_CAP`).
    static let lengthCap = 64

    public static func isSilent(_ text: String) -> Bool {
        let stripped = withoutFormatCharacters(text).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !stripped.isEmpty else { return false }
        let lines = stripped.components(separatedBy: .newlines)
            .filter { !$0.trimmingCharacters(in: .whitespaces).isEmpty }
        let candidates = [stripped, lines.first ?? stripped, lines.last ?? stripped]
        let opening = canonical(withoutLeadingCodeSpan(stripped))
        if bracketedMarkers.contains(where: opening.hasPrefix) { return true }
        if isDamagedMarker(stripped) { return true }
        return candidates.contains { isExactMarker($0) || isExactMarker(withoutCodeWrap($0)) }
    }

    /// `is_intentional_silence_response`: the whole text is a marker, give or take edge punctuation.
    static func isExactMarker(_ text: String) -> Bool {
        let stripped = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !stripped.isEmpty, stripped.unicodeScalars.count <= lengthCap else { return false }
        let depunctuated = withoutEdgePunctuation(stripped)
        let forms = depunctuated == stripped ? [stripped] : [stripped, depunctuated]
        return forms.contains { markers.contains(canonical($0)) }
    }

    /// Upper case, single spaces, no format characters and no padding inside brackets (`[ SILENT ]`).
    static func canonical(_ text: String) -> String {
        let words = withoutFormatCharacters(text).trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
            .split(whereSeparator: \.isWhitespace).joined(separator: " ")
        return words.replacingOccurrences(of: #"\[\s+"#, with: "[", options: .regularExpression)
            .replacingOccurrences(of: #"\s+\]"#, with: "]", options: .regularExpression)
    }

    /// Drops Unicode format characters (category Cf): zero-width spaces and joiners, bidi marks, BOM.
    static func withoutFormatCharacters(_ text: String) -> String {
        String(String.UnicodeScalarView(text.unicodeScalars.filter { $0.properties.generalCategory != .format }))
    }

    /// Stray punctuation at either end (`.NO_REPLY`, `*NO_REPLY*`); square brackets stay.
    static func withoutEdgePunctuation(_ text: String) -> String {
        let edge = CharacterSet.punctuationCharacters.subtracting(CharacterSet(charactersIn: "[]"))
        return text.trimmingCharacters(in: edge).trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// A whole-value code fence, then symmetric inline backticks (`_strip_code_wrap`).
    static func withoutCodeWrap(_ text: String) -> String {
        var value = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if value.hasPrefix("```"), value.hasSuffix("```"), value.count >= 6 {
            var inner = String(value.dropFirst(3).dropLast(3))
            // Up to the first newline is the fence's info string.
            if let newline = inner.firstIndex(of: "\n") { inner = String(inner[inner.index(after: newline)...]) }
            value = inner.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        while value.count >= 2, value.first == "`", value.last == "`" {
            value = value.trimmingCharacters(in: CharacterSet(charactersIn: "`")).trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return value
    }

    /// The content of a leading inline code span ("`[SILENT]` note"); a span that crosses a line is
    /// a fenced block, not a marker (`_strip_leading_code_span`).
    static func withoutLeadingCodeSpan(_ text: String) -> String {
        guard text.hasPrefix("`") else { return text }
        let run = text.prefix { $0 == "`" }.count
        let rest = text.dropFirst(run)
        guard let close = rest.range(of: String(repeating: "`", count: run)) else { return text }
        let inner = rest[..<close.lowerBound]
        return inner.contains("\n") ? text : inner.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// A whole reply that is `[SILENT]` damaged in transit or by the model: one bracketed token whose
    /// letters are within one edit of "silent" (closing bracket optional), or an unclosed cut of the
    /// marker (`[`, `[SIL`). `[URGENT]`, `[SILVER]` and a damaged marker with words after it are not.
    static func isDamagedMarker(_ text: String) -> Bool {
        let folded = withoutFormatCharacters(text).precomposedStringWithCompatibilityMapping.lowercased()
        let form = withoutEdgePunctuation(withoutCodeWrap(folded))
        guard form.unicodeScalars.count <= lengthCap, form.hasPrefix("[") else { return false }
        var rest = form.dropFirst().drop { $0.isWhitespace }
        let letters = rest.prefix { !$0.isWhitespace && $0 != "[" && $0 != "]" }
        rest = rest.dropFirst(letters.count).drop { $0.isWhitespace }
        let closed = rest.first == "]"
        if closed { rest = rest.dropFirst() }
        guard rest.isEmpty else { return false }
        let silent = "silent"
        return (!closed && silent.hasPrefix(letters)) || withinOneEdit(String(letters), silent)
    }

    /// Optimal-string-alignment distance of at most one: a letter dropped, added, replaced or swapped.
    static func withinOneEdit(_ a: String, _ b: String) -> Bool {
        let a = Array(a), b = Array(b)
        guard abs(a.count - b.count) <= 1 else { return false }
        if a.count == b.count {
            let diffs = a.indices.filter { a[$0] != b[$0] }
            return diffs.count <= 1 || (diffs.count == 2 && diffs[1] == diffs[0] + 1
                && a[diffs[0]] == b[diffs[1]] && a[diffs[1]] == b[diffs[0]])
        }
        let (short, long) = a.count < b.count ? (a, b) : (b, a)
        return long.indices.contains { index in
            var trimmed = long
            trimmed.remove(at: index)
            return trimmed == short
        }
    }
}
