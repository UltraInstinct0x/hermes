import Foundation

/// What Talk's voice says of a turn it handed to Hermes, as the turn's spoken script grows (`docs/neo-codex-live.md` §2).
///
/// The gateway's own Realtime lane hears whole sentences as they stream, then the rest when the turn settles. A lane
/// that reads a result once (the Codex lane) hears nothing until the turn is done, then the finished script whole:
/// Hermes clears narration it streamed before a tool (`LiveTurn`), so sentences sent early can be words the answer no
/// longer has.
public enum DelegatedSpeech {
    public struct Piece: Equatable, Sendable {
        public let text: String
        /// The turn is done: a whole-result lane sends what it holds now.
        public let final: Bool
    }

    /// The piece to say now, if any, and how much of `spoken` has been said after it.
    public static func next(spoken: String, sent: Int, finished: Bool, wholeResult: Bool) -> (piece: Piece?, sent: Int) {
        if wholeResult {
            guard finished, !spoken.isEmpty else { return (nil, sent) }
            return (Piece(text: spoken, final: true), spoken.count)
        }
        guard finished else {
            guard let boundary = spoken.range(of: ". ", options: .backwards)?.upperBound else { return (nil, sent) }
            let cut = spoken.distance(from: spoken.startIndex, to: boundary)
            guard cut > sent else { return (nil, sent) }
            return (Piece(text: String(spoken.dropFirst(sent).prefix(cut - sent)), final: false), cut)
        }
        // The last piece, even when empty, once anything was said.
        guard spoken.count > sent || sent > 0 else { return (nil, sent) }
        return (Piece(text: String(spoken.dropFirst(sent)), final: true), max(sent, spoken.count))
    }
}
