import Testing
@testable import HermesKit

@Suite("Realtime captions show the sentence being said")
struct RealtimeCaptionTests {
    @Test func onlyTheSentenceStillComingInShows() {
        #expect(RealtimeCaption.current("Tamam, ekrana koydum. Şimdi takvime bakıyorum ve") == "Şimdi takvime bakıyorum ve")
    }

    @Test func aFinishedReplyShowsItsLastSentence() {
        #expect(RealtimeCaption.current("İlk cümle bitti. İkinci cümle de bitti!") == "İkinci cümle de bitti!")
    }

    @Test func aShortNewSentenceKeepsTheOneBefore() {
        #expect(RealtimeCaption.current("Ekrana bir özet koydum. Tamam mı?") == "Ekrana bir özet koydum. Tamam mı?")
    }

    @Test func aLongSentenceIsCutAtAWordFromItsEnd() {
        let long = String(repeating: "kelime ", count: 60) + "son"
        let caption = RealtimeCaption.current(long)
        #expect(caption.count <= RealtimeCaption.limit)
        #expect(caption.hasSuffix("kelime son"))
        #expect(caption.first == "k")
    }

    @Test func numbersAndSpacingDoNotSplitSentences() {
        #expect(RealtimeCaption.sentences("Sürüm 1.5 hazır.  Devam   ediyorum") == ["Sürüm 1.5 hazır.", "Devam ediyorum"])
    }

    @Test func anAbbreviationDoesNotEndASentence() {
        #expect(RealtimeCaption.current("Your results are in. Ask Dr. Morgan about your results.") == "Ask Dr. Morgan about your results.")
    }

    @Test func japaneseSentencesEndWithoutASpace() {
        #expect(RealtimeCaption.current("準備ができました。次に予定を確認します。") == "次に予定を確認します。")
    }

    /// A stream that has just started a new sentence shows its first words with the one before.
    @Test func aSentenceJustStartedKeepsTheOneBefore() {
        #expect(RealtimeCaption.current("Ekrana bir özet koydum. Şimdi") == "Ekrana bir özet koydum. Şimdi")
    }

    @Test func nothingSaidShowsNothing() {
        #expect(RealtimeCaption.current("   ") == "")
    }
}
