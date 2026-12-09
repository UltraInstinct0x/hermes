import CoreGraphics
import Foundation
import Testing
@testable import HermesKit

struct BoardCardAttentionTests {
    private let workflow = BoardWorkflow(
        columns: ["triage", "todo", "ready", "blocked", "done"].map { BoardColumn(key: $0, label: $0) },
        manual: ["blocked": ["done", "ready", "todo", "triage"]]
    )

    private func blocked(_ kind: String?, failures: Int = 0, error: String? = nil) -> BoardCard {
        var card = BoardCard(id: "t_1", title: "Ship it", column: "blocked", assignee: "appdev")
        card.blockKind = kind
        card.consecutiveFailures = failures
        card.lastFailureError = error
        return card
    }

    @Test func onlyACardAskingAPersonNeedsYou() {
        #expect(blocked(nil).attention == .needsYou)
        #expect(blocked("needs_input").attention == .needsYou)
        #expect(blocked("capability").attention == .needsYou)
        #expect(blocked("transient").attention == .stopped)
        // The reported card (2026-12-09): transient, after its tries.
        #expect(blocked("transient", failures: 3, error: "timeout").attention == .stopped)
        #expect(blocked("needs_input", failures: 2, error: "boom").attention == .stopped)
        #expect(BoardCard(id: "t_2", title: "x", column: "ready").attention == nil)
        #expect(workflow.allowsRetry(blocked("transient")))
        #expect(!workflow.allowsRetry(blocked(nil)))
    }

    @Test func needsYouAndTheBadgeAgree() {
        let cards = [blocked(nil), blocked("transient", failures: 3, error: "timeout"), blocked("transient")]
            .enumerated().map { index, card in
                var card = card
                card.id = "t_\(index)"
                return card
            }
        let board = BoardInfo(slug: "default", name: "Default")
        let snapshot = BoardSnapshot(lanes: [BoardLane(key: "blocked", cards: cards)])
        let strip = BotTaskStrip(profile: "appdev", sources: [.init(board: board, snapshot: snapshot, workflow: workflow)])
        let needsYou = strip.sections.first { $0.group == .needsYou }?.cards.map(\.card.id) ?? []
        #expect(needsYou == cards.filter(BoardRequest.isWaiting).map(\.id))
        #expect(strip.sections.first { $0.group == .stopped }?.count == 2)
        #expect(strip.card("default/t_1")?.canRetry == true)
        #expect(strip.card("default/t_0")?.canRetry == false)
    }

    @Test func thePanelIsWideWhateverThePillsWidth() {
        let layer = CGRect(x: 0, y: 0, width: 402, height: 874)
        let pill = CGRect(x: 141, y: 110, width: 120, height: 36)
        let placed = BotCardsPanelPlacement.place(pill: pill, layer: layer, isLarge: false)
        #expect(placed.width == 370)
        #expect(placed.leading == 16)
        let wide = CGRect(x: 0, y: 0, width: 1024, height: 768)
        let centred = BotCardsPanelPlacement.place(pill: CGRect(x: 452, y: 80, width: 120, height: 36), layer: wide, isLarge: false)
        #expect(centred.width == 382)
        #expect(centred.leading == CGFloat(321))
        // Near the edge it stays inside.
        let edge = BotCardsPanelPlacement.place(pill: CGRect(x: 900, y: 80, width: 120, height: 36), layer: wide, isLarge: false)
        #expect(edge.leading + edge.width == CGFloat(1008))
        #expect(BotCardsPanelPlacement.place(pill: pill, layer: layer, isLarge: true).width == 370)
    }
}
