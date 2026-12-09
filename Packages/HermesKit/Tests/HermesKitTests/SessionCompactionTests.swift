import Foundation
import Testing
@testable import HermesKit

struct SessionCompactionTests {
    @Test func fencesComeFromTheAuthorityResume() {
        let snapshot: JSONValue = .object(["session_id": .string("s1"), "revision": .number(7), "execution_generation": .number(3)])
        #expect(SessionCompaction.Fences(resume: snapshot) == .init(revision: 7, generation: 3))
        // An older gateway's resume has no revision: the legacy call is used.
        #expect(SessionCompaction.Fences(resume: .object(["session_id": .string("s1")])) == nil)
    }

    @Test func mutateParamsAreExactlyWhatTheAuthorityAccepts() {
        let compaction = SessionCompaction(requestID: "r1")
        let params = compaction.mutateParams(sessionID: "s1", profile: "writer", fences: .init(revision: 7, generation: 3))
        // `_FIELDS` plus `expected_generation`, and `profile` (stripped by the router).
        #expect(Set(params.keys) == ["session_id", "request_id", "expected_revision", "expected_generation", "operation", "payload", "profile"])
        #expect(params["operation"] == .string("compress"))
        #expect(params["payload"] == .object([:]))
        #expect(params["expected_revision"]?.truncatedIntValue == 7)
        let bare = compaction.mutateParams(sessionID: "s1", profile: nil, fences: .init(revision: 1, generation: nil), focus: "the API")
        #expect(bare["profile"] == nil && bare["expected_generation"] == nil)
        #expect(bare["payload"]?["focus"] == .string("the API"))
        #expect(bare["request_id"] == params["request_id"])
    }

    @Test func aFenceRefusalRetriesWithTheFencesItCarries() {
        let conflict = GatewayRPCError(code: 4001, message: "revision_conflict",
                                       data: .object(["reason": .string("revision_conflict"), "revision": .number(9), "execution_generation": .number(4)]))
        #expect(SessionCompaction.Fences(retrying: conflict) == .init(revision: 9, generation: 4))
        let busy = GatewayRPCError(code: 4001, message: "session_busy", data: .object(["reason": .string("session_busy")]))
        #expect(SessionCompaction.Fences(retrying: busy) == nil)
        // No fresh revision on it: not retried blind.
        let bareConflict = GatewayRPCError(code: 4001, message: "stale_generation", data: .object(["reason": .string("stale_generation")]))
        #expect(SessionCompaction.Fences(retrying: bareConflict) == nil)
    }

    @Test func refusalsReadAsPlainWordsNotAsAnOldGateway() {
        let unknown = GatewayRPCError(code: -32601, message: "unknown method: session.compress")
        #expect(SessionCompaction.line(for: unknown) == "This gateway can't compact chats.")
        let busy = GatewayRPCError(code: 4001, message: "session_busy", data: .object(["reason": .string("session_busy")]))
        #expect(SessionCompaction.line(for: busy)?.contains("busy") == true)
        #expect(SessionCompaction.line(for: GatewayRPCError(code: 4001, message: "not_found")) == "Hermes doesn't have this chat anymore.")
        #expect(SessionCompaction.line(for: GatewayRPCError(code: 4001, message: "something_new")) == nil)
        #expect(SessionCompaction.line(for: URLError(.timedOut)) == nil)
    }

    @Test func aRefusalGoesBackToTheComposerNotRoundTheSendLoop() {
        let refused = SessionCompaction.Refused("This chat is busy. Compact it when the Bot is done.")
        #expect(SendFailure.overSocket(refused) == .refused)
        #expect(refused.errorDescription == "This chat is busy. Compact it when the Bot is done.")
    }

    @Test func headlineOrNothingToCompact() {
        #expect(SessionCompaction.headline(.object(["summary": .object(["headline": .string("Compressed 40 messages")])])) == "Compressed 40 messages")
        #expect(SessionCompaction.headline(.object(["status": .string("noop")])) == "Nothing to compact yet.")
        #expect(SessionCompaction.headline(.object([:])) == nil)
    }
}
