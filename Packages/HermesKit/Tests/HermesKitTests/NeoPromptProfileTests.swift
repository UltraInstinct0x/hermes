import Foundation
import Testing
@testable import HermesKit
import HermesPush

struct NeoBotChatApprovalTests {
    private func event(_ type: String, _ payload: String) throws -> GatewayEvent {
        GatewayEvent(type: type, sessionID: "a1b2c3d4", seq: 7, payload: try #require(JSONValue.parse(payload)))
    }

    private func askedApproval(_ id: String = "ap-1", generation: Int = 3, timeout: String = "") throws -> RunPrompt {
        let frame = try event("approval.request", #"{"kind":"approval","prompt_id":"\#(id)","execution_generation":\#(generation),"command":"rm -rf build","description":"Delete build","choices":["once","deny","session","always"]\#(timeout)}"#)
        guard case .asked(let prompt)? = SessionPromptEvent(frame) else {
            Issue.record("approval.request didn't decode")
            throw CancellationError()
        }
        return prompt
    }

    private func askedQuestion() throws -> RunPrompt {
        let frame = try event("clarify.request", #"{"kind":"clarify","prompt_id":"cl-1","execution_generation":3,"question":"Which region?","choices":["Europe","US East"],"multi_select":false}"#)
        guard case .asked(let prompt)? = SessionPromptEvent(frame) else {
            Issue.record("clarify.request didn't decode")
            throw CancellationError()
        }
        return prompt
    }

    @Test func aSecondaryBotPromptCarriesItsProfile() throws {
        var approvals = SessionPrompts()
        _ = approvals.ask(try askedApproval())
        let answeredApproval = approvals.answer("ap-1", result: .object(["choice": .string("once")]),
                                                sessionID: "a1b2c3d4", profile: "writer")
        let approvalCall = try #require(answeredApproval)
        #expect(approvalCall.method == "approval.respond")
        #expect(Set(approvalCall.params.keys) == ["session_id", "execution_generation", "prompt_id", "choice", "profile"])
        #expect(approvalCall.params["profile"] == .string("writer"))

        var questions = SessionPrompts()
        _ = questions.ask(try askedQuestion())
        let answeredQuestion = questions.answer("cl-1", result: .object(["answers": .object(["cl-1": .string("Europe")])]),
                                                sessionID: "a1b2c3d4", profile: "writer")
        let questionCall = try #require(answeredQuestion)
        #expect(questionCall.method == "clarify.respond")
        #expect(Set(questionCall.params.keys) == ["session_id", "execution_generation", "prompt_id", "answer", "profile"])
        #expect(questionCall.params["profile"] == .string("writer"))

        var emptyProfile = SessionPrompts()
        _ = emptyProfile.ask(try askedQuestion())
        let answeredPlain = emptyProfile.answer("cl-1", result: .object(["answers": .object(["cl-1": .string("Europe")])]),
                                                sessionID: "a1b2c3d4", profile: "")
        let plainCall = try #require(answeredPlain)
        #expect(plainCall.params["profile"] == nil)
    }
}

struct NeoNotificationAnswerTests {
    private static let stored = "20260101_120000_ab12cd"
    private static let runtime = "rt-7f3a"

    /// A 0.23 `session.resume` snapshot: the live session id, its generation and the prompts it waits on.
    private static func snapshot(prompts: [JSONValue], openRequests: [JSONValue] = []) -> JSONValue {
        .object([
            "session_id": .string(runtime), "execution_generation": .number(3),
            "prompts": .array(prompts), "open_requests": .array(openRequests),
        ])
    }

    private static func approvalPrompt(_ id: String, command: String = "rm -rf build", choices: [String] = ["once", "deny", "session", "always"]) -> JSONValue {
        .object([
            "kind": .string("approval"), "prompt_id": .string(id), "execution_generation": .number(3),
            "command": .string(command), "description": .string("recursive delete"),
            "choices": .array(choices.map(JSONValue.string)),
        ])
    }

    private static func clarifyPrompt(_ id: String, question: String, choices: [String] = []) -> JSONValue {
        .object([
            "kind": .string("clarify"), "prompt_id": .string(id), "execution_generation": .number(3),
            "question": .string(question), "choices": .array(choices.map(JSONValue.string)), "multi_select": .bool(false),
        ])
    }

    private func call(_ answer: NotificationAnswer) throws -> SessionPromptCall {
        guard case .prompt(let call) = answer else {
            Issue.record("expected the prompt's own call, got \(answer)")
            throw CancellationError()
        }
        return call
    }

    @Test func aSecondaryBotNotificationAnswerCarriesItsProfile() throws {
        let approvalSnapshot = Self.snapshot(prompts: [Self.approvalPrompt("apr_1")])
        let approvalCall = try call(NotificationAnswer.approval(requestID: "apr_1", choice: .once, sessionID: Self.stored,
                                                                profile: "writer", snapshot: approvalSnapshot))
        #expect(approvalCall.params["profile"] == .string("writer"))

        let questionSnapshot = Self.snapshot(prompts: [Self.clarifyPrompt("clr_a", question: "Ship it?", choices: ["Yes", "No"])])
        let questionCall = try call(NotificationAnswer.question(wanted: "Ship it?", answer: "Yes", sessionID: Self.stored,
                                                                profile: "writer", snapshot: questionSnapshot))
        #expect(questionCall.params["profile"] == .string("writer"))
    }
}
