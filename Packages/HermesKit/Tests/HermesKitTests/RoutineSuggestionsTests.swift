import Foundation
import Testing
@testable import HermesKit

@Suite struct RoutineSuggestionsTests {
    private static func reply(_ output: String, type: String = "plugin") -> JSONValue {
        .object(["type": .string(type), "output": .string(output)])
    }

    @Test func listDecodesCatalogAndSkillFields() async throws {
        let client = RoutineSuggestionsClient { method, params in
            #expect(method == "command.dispatch")
            #expect(params == ["name": .string("neo-suggestions"), "arg": .string(#"list {"seed":true}"#)])
            return Self.reply(#"""
                {"ok":true,"suggestions":[{"id":"s1","title":"Daily briefing","description":"Morning summary","schedule":"0 8 * * *","source":"catalog","dedup_key":"catalog:daily-briefing","status":"pending","created_at":"2026-10-12T09:00:00+02:00"},{"id":"s2","title":"Notes digest","description":"Action items","schedule":"every 1d","source":"blueprint","dedup_key":"blueprint:notes","status":"pending","created_at":"2026-10-12T09:00:00+02:00"}]}
                """#)
        }
        let rows = try await client.list()
        #expect(rows.map(\.source) == ["catalog", "blueprint"])
        let first = try #require(rows.first)
        #expect(first.id == "s1")
        #expect(first.title == "Daily briefing")
        #expect(first.description == "Morning summary")
        #expect(first.schedule == "0 8 * * *")
        #expect(first.dedupKey == "catalog:daily-briefing")
        #expect(first.status == "pending")
        #expect(first.createdAt == "2026-10-12T09:00:00+02:00")
    }

    @Test func emptyListCanSkipSeeding() async throws {
        let client = RoutineSuggestionsClient { _, params in
            #expect(params["arg"] == .string(#"list {"seed":false}"#))
            return Self.reply(#"{"ok":true,"suggestions":[]}"#, type: "exec")
        }
        #expect(try await client.list(seed: false).isEmpty)
    }

    @Test func addAndDismissUseTheExactID() async throws {
        let client = RoutineSuggestionsClient { method, params in
            #expect(method == "command.dispatch")
            #expect(params["name"] == .string("neo-suggestions"))
            switch params["arg"]?.stringValue {
            case #"accept {"id":"s1"}"#: return Self.reply(#"{"ok":true,"job":{"id":"j1"}}"#, type: "exec")
            case #"dismiss {"id":"s2"}"#: return Self.reply(#"{"ok":true,"dismissed":true}"#, type: "exec")
            default: throw RoutineSuggestionsClient.Failure.malformed
            }
        }
        try await client.accept("s1")
        try await client.dismiss("s2")
    }

    @Test(arguments: [
        GatewayRPCError(code: 4018, message: "not a quick/plugin/bundle/skill command"),
        GatewayRPCError(code: 4001, message: "unsupported_command", data: .object(["reason": .string("unsupported_command")])),
    ])
    func missingPluginIsUnavailable(error: GatewayRPCError) async {
        let client = RoutineSuggestionsClient { _, _ in throw error }
        await #expect(throws: RoutineSuggestionsClient.Failure.unavailable) { try await client.list() }
    }

    @Test func incompatibleAgentIsUnavailable() async {
        let client = RoutineSuggestionsClient { _, _ in Self.reply(#"{"ok":false,"error":"unavailable"}"#) }
        await #expect(throws: RoutineSuggestionsClient.Failure.unavailable) { try await client.list() }
    }

    @Test func refusalIsNotAnEmptyListOrSuccess() async {
        let client = RoutineSuggestionsClient { _, _ in Self.reply(#"{"ok":false,"error":"not_found"}"#) }
        await #expect(throws: RoutineSuggestionsClient.Failure.refused("not_found")) { try await client.dismiss("gone") }
    }

    @Test func malformedRepliesAreNotSuccess() async {
        let client = RoutineSuggestionsClient { _, _ in Self.reply(#"{"ok":true}"#) }
        await #expect(throws: RoutineSuggestionsClient.Failure.malformed) { try await client.list() }
        await #expect(throws: RoutineSuggestionsClient.Failure.malformed) { try await client.accept("s1") }
        await #expect(throws: RoutineSuggestionsClient.Failure.malformed) { try await client.dismiss("s1") }
    }
}
