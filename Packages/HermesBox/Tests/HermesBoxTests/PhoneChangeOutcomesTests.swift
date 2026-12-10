import Foundation
import Testing
@testable import HermesBox

struct PhoneChangeOutcomesTests {
    private func entry(_ id: String, _ answer: PhoneChangeOutcomes.Entry.Answer = .applied, byPerson: Bool = true,
                       at: Date = Date(timeIntervalSince1970: 1_800_000_000)) -> PhoneChangeOutcomes.Entry {
        PhoneChangeOutcomes.Entry(id: id, answer: answer, approvedByPerson: byPerson, at: at,
                                  summary: "Move “Dentist” to Friday 10:00", kind: .updateEvent)
    }

    private func change(_ id: String) -> PhoneChange {
        PhoneChange(id: id, kind: .updateEvent, summary: "Move", createdAt: Date(timeIntervalSince1970: 1_800_000_000),
                    expiresAt: Date(timeIntervalSince1970: 1_900_000_000))
    }

    @Test func anAnswerIsKeptByIdAndSurvivesARelaunch() {
        var outcomes = PhoneChangeOutcomes()
        outcomes.record(entry("ch_aaaaaaaaaaaa", .declined))
        let again = PhoneChangeOutcomes.decode(outcomes.encoded())
        #expect(again == outcomes)
        #expect(again["ch_aaaaaaaaaaaa"]?.answer == .declined)
        #expect(again["ch_bbbbbbbbbbbb"] == nil)
    }

    @Test func aSecondAnswerForTheSameChangeReplacesTheFirst() {
        var outcomes = PhoneChangeOutcomes()
        outcomes.record(entry("ch_aaaaaaaaaaaa", .failed))
        outcomes.record(entry("ch_aaaaaaaaaaaa", .applied))
        #expect(outcomes.entries.count == 1)
        #expect(outcomes["ch_aaaaaaaaaaaa"]?.answer == .applied)
    }

    @Test func theOldestGoFirstPastTheLimit() {
        var outcomes = PhoneChangeOutcomes()
        for index in 0..<(PhoneChangeOutcomes.limit + 5) { outcomes.record(entry("ch_\(index)abcdefgh")) }
        #expect(outcomes.entries.count == PhoneChangeOutcomes.limit)
        #expect(outcomes["ch_0abcdefgh"] == nil)
        #expect(outcomes["ch_\(PhoneChangeOutcomes.limit + 4)abcdefgh"] != nil)
    }

    @Test func aDamagedOrMissingListReadsEmpty() {
        #expect(PhoneChangeOutcomes.decode(nil).entries.isEmpty)
        #expect(PhoneChangeOutcomes.decode(Data("{".utf8)).entries.isEmpty)
    }

    @Test func theHandledListKeepsItsOldShape() throws {
        // `neo.phone.handled.v1` is unchanged: the answers live under their own key.
        let old = try JSONDecoder().decode(PhoneHandledChanges.self, from: Data(#"{"ids": ["ch_aaaaaaaaaaaa"]}"#.utf8))
        #expect(old.contains("ch_aaaaaaaaaaaa"))
    }

    @Test func theStepShowsWaitingThenTheAnswer() {
        let mention = PhoneChangeMention.Mention(id: "ch_aaaaaaaaaaaa", asksPerson: true)
        let waiting = change("ch_aaaaaaaaaaaa")
        #expect(PhoneChangeStepState.of(mention, waiting: [waiting], outcomes: PhoneChangeOutcomes()) == .waiting(waiting))
        var outcomes = PhoneChangeOutcomes()
        outcomes.record(entry("ch_aaaaaaaaaaaa", .declined))
        // The answer wins over a waiting copy a sync hasn't dropped yet.
        #expect(PhoneChangeStepState.of(mention, waiting: [waiting], outcomes: outcomes) == .answered(entry("ch_aaaaaaaaaaaa", .declined)))
        #expect(PhoneChangeStepState.of(mention, waiting: [], outcomes: PhoneChangeOutcomes()) == .unknown)
        let queued = PhoneChangeMention.Mention(id: "ch_aaaaaaaaaaaa", asksPerson: false)
        #expect(PhoneChangeStepState.of(queued, waiting: [], outcomes: PhoneChangeOutcomes()) == .queued)
    }

    @Test func theLineSaysWhoAnswered() {
        #expect(entry("ch_aaaaaaaaaaaa", .applied, byPerson: true).line == "Approved")
        #expect(entry("ch_aaaaaaaaaaaa", .applied, byPerson: false).line == "Applied")
        #expect(entry("ch_aaaaaaaaaaaa", .declined).line == "Declined")
        #expect(entry("ch_aaaaaaaaaaaa", .failed).line == "Couldn't make it")
    }
}
