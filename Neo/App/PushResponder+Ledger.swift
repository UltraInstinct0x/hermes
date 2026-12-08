import HermesKit
import HermesPush

extension PushResponder {
    // A fallback from a previous version must never authorize an approval.
    nonisolated static let legacyNeoFallbackBody = "Open Neo to answer."

    /// A `clarify` answer uses the exact request's question ids, never its displayed text.
    @MainActor
    static func answerNeoQuestion(_ notice: PushNotice, with text: String, center: PushCenter) async throws {
        guard !notice.isExpired(), let id = notice.ledgerID ?? notice.requestID, !id.isEmpty else {
            throw Failure.expired
        }
        let (workspace, _) = try gateway(for: notice, center: center)
        if notice.ledgerID != nil {
            return try await answerLedgerQuestion(notice, ledgerID: id, text: text, workspace: workspace)
        }
        let profile = notice.profileID ?? notice.profile
        try await withSocket(workspace) { request in
            guard let session = notice.answer?.sessionID ?? notice.chatID, !session.isEmpty else { throw Failure.expired }
            let snapshot = try await request("session.resume", resumeParams(notice, session: session))
            let prompts = snapshot["prompts"]?.arrayValue ?? []
            let matches = prompts.filter { $0["prompt_id"]?.stringValue == id && $0["kind"]?.stringValue == "clarify" }
            if !matches.isEmpty {
                guard matches.count == 1 else { throw Failure.expired }
                guard matches[0]["multi_select"]?.boolValue != true else { throw Failure.answerInApp }
                var book = SessionPrompts()
                _ = book.list(.array(matches))
                let result: JSONValue = .object(["answers": .object([id: .string(text)])])
                guard let call = book.answer(id, result: result, sessionID: snapshot["session_id"]?.stringValue ?? session,
                                             profile: profile) else {
                    throw Failure.expired
                }
                try await send(.prompt(call), request)
                return
            }
            guard let exact = ExactClarifyAnswer.request(in: snapshot, requestID: id) else { throw Failure.expired }
            let result = try singleClarificationAnswer(exact, text: text)
            if case .noLongerPending = try await RequestLedgerClient(transport: request).answer(ledgerID: id, profile: nil, result: result) {
                throw Failure.expired
            }
        }
    }

    static func singleClarificationAnswer(_ request: GatewayServerRequest, text: String) throws -> [String: JSONValue] {
        guard let target = HermesRequest.parse(request), case .clarify(let items) = target.kind else {
            throw Failure.expired
        }
        guard items.count == 1, !items[0].multiSelect else { throw Failure.answerInApp }
        return ["answers": .object([items[0].id: .string(text)])]
    }

    @MainActor
    static func approveLedger(_ notice: PushNotice, ledgerID: String, choice: ApprovalChoice, workspace: BotWorkspace) async throws {
        guard !ledgerID.isEmpty, !notice.isExpired() else { throw Failure.expired }
        try await withLedgerSocket(notice, workspace: workspace) { request in
            let client = RequestLedgerClient(transport: request)
            let answer = try await client.answer(ledgerID: ledgerID, profile: notice.profileID ?? notice.profile,
                                                 result: ["choice": .string(choice.rawValue)])
            if case .noLongerPending = answer { throw Failure.expired }
        }
    }

    @MainActor
    static func answerLedgerQuestion(_ notice: PushNotice, ledgerID: String, text: String, workspace: BotWorkspace) async throws {
        guard let ledger = try await workspace.roster?.backendClient.federatedLedger(),
              let questions = ExactClarifyAnswer.questions(in: ledger, ledgerID: ledgerID),
              questions.allSatisfy({ $0["qid"]?.stringValue?.isEmpty == false }) else { throw Failure.expired }
        let exact = GatewayServerRequest(id: ledgerID, method: "clarify", params: .object(["questions": .array(questions)]))
        let result = try singleClarificationAnswer(exact, text: text)
        try await withLedgerSocket(notice, workspace: workspace) { request in
            let client = RequestLedgerClient(transport: request)
            if case .noLongerPending = try await client.answer(ledgerID: ledgerID, profile: notice.profileID ?? notice.profile, result: result) {
                throw Failure.expired
            }
        }
    }

    @MainActor
    private static func withLedgerSocket<Result>(
        _ notice: PushNotice, workspace: BotWorkspace, _ body: @MainActor (@escaping Request) async throws -> Result
    ) async throws -> Result {
        guard notice.ledgerID != nil, let alias = notice.gatewayID else {
            return try await withSocket(workspace, body)
        }
        guard let link = workspace.bot.backend else { throw Failure.noBackend }
        let backend = workspace.roster?.backendClient ?? BackendClient(
            baseURL: link.url, credential: PushCenter.shared.model?.backendCredential(for: workspace.bot)
        )
        let socket = try await backend.ledgerSocket(gatewayID: alias, identity: .hermesApp)
        defer { Task { await socket.close() } }
        try await socket.connect()
        return try await body { method, params in try await socket.request(method, params, timeout: .seconds(20)) }
    }
}
