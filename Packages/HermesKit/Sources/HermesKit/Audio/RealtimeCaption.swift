import Foundation
import NaturalLanguage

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

    /// The text's sentences, by the language's own rules (`NLTokenizer`, as spoken text splits them): "Dr." doesn't end
    /// one and "。" does. Trimmed; the last may be unfinished.
    static func sentences(_ text: String) -> [String] {
        let tokenizer = NLTokenizer(unit: .sentence)
        tokenizer.string = text
        var sentences: [String] = []
        tokenizer.enumerateTokens(in: text.startIndex..<text.endIndex) { range, _ in
            append(&sentences, String(text[range]))
            return true
        }
        return sentences
    }

    private static func append(_ sentences: inout [String], _ sentence: String) {
        let trimmed = sentence.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        if !trimmed.isEmpty { sentences.append(trimmed) }
    }

    /// Words by the language's rules, so a sentence in a language written without spaces isn't one "word".
    private static func words(_ sentence: String) -> Int {
        let tokenizer = NLTokenizer(unit: .word)
        tokenizer.string = sentence
        return tokenizer.tokens(for: sentence.startIndex..<sentence.endIndex).count
    }
}
