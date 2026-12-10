import HermesActivityKit
import HermesKit

extension ConversationModel {
    /// A Needs You request opened in this chat (an approval or a question): the ones a sync with Hermes takes down.
    var hasLedgerRequests: Bool { ledgerApproval != nil || ledgerClarification != nil }

    /// Something of Neo's docks above the composer: a Needs You request, or a phone change this Bot asked for.
    var hasLedgerCards: Bool { hasLedgerRequests || showsPhoneChange }

    /// A phone change this Bot asked for waits (`waitingPhoneChange`): its card docks above the composer, stacked over
    /// any request of the chat's own, never hidden by one (docs/neo-phone.md §2).
    var showsPhoneChange: Bool {
        #if os(iOS)
        waitingPhoneChange != nil
        #else
        false
        #endif
    }

    func scopeToLedgerProfile(_ profile: String) {
        ledgerProfile = profile
    }

    func syncLedgerCards() async {
        guard let roster = gatewayRoster, let runtime = runtimeSessionID, !Task.isCancelled else { return }
        let approval = ledgerApproval?.reference
        let clarification = ledgerClarification?.reference
        guard let owner = approval?.sessionId ?? clarification?.sessionId else { return }
        var params: [String: JSONValue] = ["session_id": .string(owner), "omit_messages": .bool(true)]
        if let profile = gatewayProfile { params["profile"] = .string(profile) }
        // Unlike events.since, resume on the attached chat includes the canonical prompts.
        guard let snapshot = try? await roster.request("session.resume", params, timeout: .seconds(10)),
              runtime == runtimeSessionID, !Task.isCancelled else { return }
        if snapshot["session_id"]?.stringValue == runtime, let open = RequestSync.openIDs(snapshot["open_requests"]) {
            takeDownEndedRequests(open: open)
        }
        if ledgerApproval?.reference == approval, ledgerClarification?.reference == clarification {
            takeDownEndedLedgerCards(in: snapshot)
        }
    }

    func takeDownEndedLedgerCards(in snapshot: JSONValue) {
        func ended(_ reference: RequestReference?, kind: String) -> Bool {
            guard let reference, let generation = reference.executionGeneration, !reference.isFrame else { return false }
            return RequestSync.nativePromptEnded(in: snapshot, sessionID: reference.sessionId, promptID: reference.requestId,
                                                 generation: generation, kind: kind)
        }
        let approvalEnded = ended(ledgerApproval?.reference, kind: "approval")
        let clarificationEnded = ended(ledgerClarification?.reference, kind: "clarify")
        guard approvalEnded || clarificationEnded else { return }
        moveCards {
            if approvalEnded { ledgerApproval = nil }
            if clarificationEnded { ledgerClarification = nil }
        }
        recordRequestOutcome(.noLongerWaiting)
    }

    func recordRequestOutcome(_ outcome: RequestActivityAttributes.ContentState.Outcome) {
        addReceipt(RequestActivityPresentation.finalLine(outcome, answeredBy: nil), symbol: "checkmark.circle")
    }

    func settleNeedsYouRequest(_ id: String, receipt: String? = nil) {
        // The composer can answer the attached session card while a ledger deep link is up.
        if ledgerApproval?.reference.requestId == id { ledgerApproval = nil }
        if ledgerClarification?.reference.requestId == id { ledgerClarification = nil }
        guard let workspace else { return }
        workspace.app?.needsYou.settleRequest(id,
            sessionIDs: Set([runtimeSessionID, sessionID].compactMap { $0 }),
            profile: gatewayProfile, workspace: workspace, receipt: receipt)
    }

    /// A ledger deep link and the attached session can both represent the same prompt.
    /// Closing only the deep-link card would reveal its still-actionable session copy.
    func finishLedgerRequest(_ reference: RequestReference, outcome: RequestActivityAttributes.ContentState.Outcome) {
        let id = reference.requestId
        if ledgerApproval?.reference == reference { ledgerApproval = nil }
        if ledgerClarification?.reference == reference { ledgerClarification = nil }
        clearAttachedRequest(id)
        recordRequestOutcome(outcome)
        settleNeedsYouRequest(id, receipt: RequestActivityPresentation.finalLine(outcome, answeredBy: nil))
    }
}
