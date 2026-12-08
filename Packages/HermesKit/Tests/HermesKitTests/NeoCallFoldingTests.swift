import Foundation
import Testing
@testable import HermesKit

struct NeoCallFoldingTests {
    @Test func aCallWithNoRowsInTheChatGetsItsCardWhereItHappened() {
        let call = UUID()
        let start = Date(timeIntervalSince1970: 1_792_000_000)
        let items: [TranscriptItem] = [
            .user(UserEntry(id: "before", text: "before", timestamp: start.addingTimeInterval(-60))),
            .assistant(AssistantTurn(id: "r0", answer: "r0", startedAt: start.addingTimeInterval(-55))),
            .user(UserEntry(id: "after", text: "after", timestamp: start.addingTimeInterval(400)))
        ]
        let folds = CallFolding.folds(items, spans: [.init(id: call, start: start, end: start.addingTimeInterval(120))])
        #expect(folds.rows.isEmpty)
        #expect(folds.cardAfter == ["r0": call])
    }
}
