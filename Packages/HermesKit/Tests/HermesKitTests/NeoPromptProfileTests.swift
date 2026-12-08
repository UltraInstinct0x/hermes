import Testing
@testable import HermesKit
import HermesPush

extension BotChatApprovalTests {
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

extension NotificationAnswerTests {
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
