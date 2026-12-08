import Foundation

/// Hermes Neo: what Talk's big captions show while GPT-Live speaks (`docs/neo-codex-live.md` §5).
///
/// Hermes Voice shows the sentence being said; GPT-Live only gives the reply's words as they come, so the caption is
/// the sentence still coming in (with the one before it while it's only a few words), never the whole reply.
public enum RealtimeCaption {
    /// At most this many characters, cut at a word.
    public static let limit = 160
    /// A sentence this short (in words) keeps the one before it on screen, so it doesn't flash alone.
    public static let shortSentence = 3

    /// The sentence being said in `text` (the reply so far).
    public static func current(_ text: String) -> String {
        let sentences = Self.sentences(text)
        guard let last = sentences.last else { return "" }
        var shown = last
        if sentences.count > 1, words(last) < shortSentence {
            shown = sentences[sentences.count - 2] + " " + last
        }
        guard shown.count > limit else { return shown }
        let tail = String(shown.suffix(limit))
        guard let space = tail.firstIndex(where: \.isWhitespace) else { return tail }
        return String(tail[tail.index(after: space)...])
    }

    /// The text's sentences, each ending at `.`, `!`, `?` or `…` followed by a space, trimmed; the last may be unfinished.
    static func sentences(_ text: String) -> [String] {
        var sentences: [String] = []
        var current = ""
        var previous: Character?
        for character in text {
            if character.isWhitespace, let previous, ".!?…".contains(previous) {
                append(&sentences, current)
                current = ""
            } else {
                current.append(character)
            }
            previous = character
        }
        append(&sentences, current)
        return sentences
    }

    private static func append(_ sentences: inout [String], _ sentence: String) {
        let trimmed = sentence.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        if !trimmed.isEmpty { sentences.append(trimmed) }
    }

    private static func words(_ sentence: String) -> Int {
        sentence.split(whereSeparator: \.isWhitespace).count
    }
}
