import Foundation
import Testing
@testable import HermesKit

/// Widget questions in Needs You (`docs/neo-requests.md`, Widget questions): `/app-widgets open`
/// read into requests, which ones are answered on the card, and the answer they send.
struct WidgetRequestTests {
    private let gateway = UUID(uuid: (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 9))
    private let labels = ["UA 1187 · 10:55 AM → 2:20 PM", "DL 1213 · 7:00 AM → 12:35 PM", "B6 915 · 1:20 PM → 4:45 PM"]

    private func entry(_ changes: [String: JSONValue] = [:]) -> JSONValue {
        var row: [String: JSONValue] = [
            "id": "w_flights21", "rev": 1, "type": "choice", "style": "list", "select": "one", "other": false,
            "title": "Flights to San Francisco", "question": "Which flight should I book for Tuesday?",
            "options": .array(labels.map(JSONValue.string)), "bot": "hermesbot", "bot_name": "Hermesbot",
            "session_id": "20261001_120000_abcdef", "platform": "local", "created_at": 1_800_000_000,
            "private": false, "requires_signature": false, "state": "open",
        ]
        row.merge(changes) { _, new in new }
        return .object(row)
    }

    private static func payload(_ name: String) throws -> WidgetPayload {
        let json = try #require(WidgetSpec.shared.examples().first { $0.name == name }?.json)
        return try #require(WidgetReader.read(json).payload)
    }

    @Test func anOpenChoiceReadsWithItsBotChatAndLabels() throws {
        let request = try #require(WidgetRequest(json: entry(), gateway: gateway))
        #expect(request.id == WidgetRequest.ID(gateway: gateway, widget: "w_flights21", rev: 1))
        #expect(request.title == "Flights to San Francisco")
        #expect(request.question == "Which flight should I book for Tuesday?")
        #expect(request.options == labels)
        #expect(request.profile == "hermesbot")
        #expect(request.sessionID == "20261001_120000_abcdef")
        #expect(request.createdAt == Date(timeIntervalSince1970: 1_800_000_000))
        #expect(request.state == .open)
        #expect(request.answering == .inline)
    }

    @Test func theGatewaysOwnBotHasNoProfile() throws {
        let request = try #require(WidgetRequest(json: entry(["bot": "hermes"]), gateway: gateway))
        #expect(request.profile == nil)
    }

    @Test func approvalsFormsPrivateAndMultiSelectOpenTheChat() throws {
        let cases: [[String: JSONValue]] = [
            ["type": "approval", "style": .null, "options": .array([])],
            ["type": "form", "style": .null, "options": .array([])],
            ["private": true],
            ["select": "many"],
            ["requires_signature": true],
            ["options": .array((1...9).map { .string("Option \($0)") })],
            ["options": .array([])],
            ["session_id": .null],
            ["platform": "telegram"],
            ["platform": "cron"],
        ]
        for change in cases {
            let request = try #require(WidgetRequest(json: entry(change), gateway: gateway))
            #expect(request.answering == .inChat, "\(change)")
        }
    }

    @Test func aPrivateRequestKeepsNoWords() throws {
        // Even if a plugin sent them, a private widget shows only that it waits.
        let request = try #require(WidgetRequest(json: entry(["private": true]), gateway: gateway))
        #expect(request.title == nil && request.question == nil && request.options.isEmpty)
        #expect(request.isPrivate)
    }

    @Test func missingFlagsFailClosed() throws {
        var row = try #require({ if case .object(let o) = entry() { o } else { nil } }())
        row["private"] = nil
        row["requires_signature"] = nil
        let request = try #require(WidgetRequest(json: .object(row), gateway: gateway))
        #expect(request.isPrivate && request.requiresSignature && request.answering == .inChat)
    }

    @Test func entriesThatArentRequestsAreLeftOut() {
        #expect(WidgetRequest(json: entry(["type": "metric"]), gateway: gateway) == nil)
        #expect(WidgetRequest(json: entry(["state": "later"]), gateway: gateway) == nil)
        #expect(WidgetRequest(json: entry(["id": ""]), gateway: gateway) == nil)
        let answer: JSONValue = .object([
            "ok": true,
            "open": .array([entry(), entry(["state": "answered"]), "nonsense"]),
            "recent": .array([entry(["id": "w_done00001", "state": "resolved", "resolution": "done", "settled_at": 1_800_000_100]),
                              entry(["id": "w_open00001"])]),
        ])
        let list = WidgetRequest.list(answer, gateway: gateway)
        #expect(list.open.map(\.id.widget) == ["w_flights21"])
        #expect(list.recent.map(\.id.widget) == ["w_done00001"])
        #expect(list.recent.first?.resolution == "done")
        #expect(list.recent.first?.settledAt == Date(timeIntervalSince1970: 1_800_000_100))
    }

    @Test func onlyTheSameUnansweredRevisionIsStillAsked() throws {
        let request = try #require(WidgetRequest(json: entry(), gateway: gateway))
        #expect(request.isStillAsked(by: WidgetRequest(json: entry(), gateway: gateway)))
        #expect(!request.isStillAsked(by: nil))
        #expect(!request.isStillAsked(by: WidgetRequest(json: entry(["rev": 2]), gateway: gateway)))
        #expect(!request.isStillAsked(by: WidgetRequest(json: entry(["state": "answered"]), gateway: gateway)))
        #expect(!request.isStillAsked(by: WidgetRequest(json: entry(["options": .array(["Other"])]), gateway: gateway)))
    }

    @Test func anOptionBecomesTheChoicesOwnAnswer() throws {
        let payload = try Self.payload("choice-1")
        let request = try #require(WidgetRequest(json: entry(["id": .string(payload.id), "rev": .number(Double(payload.rev))]), gateway: gateway))
        let answer = try #require(request.answer(option: 2, in: payload))
        #expect(answer.widgetID == payload.id && answer.rev == payload.rev && answer.action == "answer")
        #expect(answer.values == .object(["selected": .array(["ba861"])]))
        #expect(answer.words == "B6 915 · 1:20 PM → 4:45 PM")
        #expect(request.answer(option: 3, in: payload) == nil)
        // A label that changed since the card was drawn sends nothing.
        let renamed = try #require(WidgetRequest(json: entry(["id": .string(payload.id), "options": .array(["A", "B", "C"])]), gateway: gateway))
        #expect(renamed.answer(option: 0, in: payload) == nil)
        let newer = try #require(WidgetRequest(json: entry(["id": .string(payload.id), "rev": 2]), gateway: gateway))
        #expect(newer.answer(option: 0, in: payload) == nil)
    }
}
