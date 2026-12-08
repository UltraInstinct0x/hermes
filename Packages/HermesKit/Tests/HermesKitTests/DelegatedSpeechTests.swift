@testable import HermesKit
import Testing

@Suite("Delegated speech")
struct DelegatedSpeechTests {
    /// Hermes streams narration, clears it when a tool starts, then answers in fewer words: the Codex lane gets the
    /// answer, not the narration.
    @Test func aWholeResultLaneGetsTheFinishedAnswerNotTheNarration() {
        var sent = 0
        var said: [DelegatedSpeech.Piece] = []
        for (spoken, finished) in [("I'll check the disk. One moment.", false), ("", false), ("Disk is 61% full.", true)] {
            let next = DelegatedSpeech.next(spoken: spoken, sent: sent, finished: finished, wholeResult: true)
            if let piece = next.piece { said.append(piece) }
            sent = next.sent
        }
        #expect(said == [.init(text: "Disk is 61% full.", final: true)])
    }

    @Test func aWholeResultLaneWithNothingSpokenSaysNothing() {
        let next = DelegatedSpeech.next(spoken: "", sent: 0, finished: true, wholeResult: true)
        #expect(next.piece == nil && next.sent == 0)
    }

    @Test func theStreamingLaneHearsWholeSentencesThenTheRest() {
        let first = DelegatedSpeech.next(spoken: "One. Two is com", sent: 0, finished: false, wholeResult: false)
        #expect(first.piece == .init(text: "One. ", final: false))
        let last = DelegatedSpeech.next(spoken: "One. Two is done.", sent: first.sent, finished: true, wholeResult: false)
        #expect(last.piece == .init(text: "Two is done.", final: true))
    }

    @Test func theStreamingLaneSendsAnEmptyLastPieceOnceSomethingWasSaid() {
        let last = DelegatedSpeech.next(spoken: "One. ", sent: 5, finished: true, wholeResult: false)
        #expect(last.piece == .init(text: "", final: true))
    }
}
