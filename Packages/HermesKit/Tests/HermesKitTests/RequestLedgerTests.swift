import Foundation
import Testing
@testable import HermesKit

@Suite struct RequestLedgerTests {
    @Test func discoversNativeQuestionsAndLongCommandsWithoutOpeningTheirChats() async throws {
        let source = LedgerSource.ID(gatewayID: "box", profileID: "writer")
        let live = try #require(JSONValue.parse("""
            {"session_id":"runtime","stored_session_id":"stored","execution_generation":8,"prompts":[
              {"kind":"clarify","prompt_id":"question","execution_generation":8,"question":"Which region?","choices":["US","EU"]},
              {"kind":"approval","prompt_id":"command","execution_generation":8,"command":"echo ready","choices":["once","deny"]},
              {"kind":"approval","prompt_id":"stale","execution_generation":7,"command":"echo stale","choices":["once","deny"]}
            ]}
            """))
        let scan = try await RequestLedgerClient.scanLegacyRequests(source: source) { method, params in
            #expect(params["profile"] == .string("writer"))
            if method == "session.list" {
                return .object(["sessions": .array([.object(["id": .string("stored")])])])
            }
            #expect(method == "session.resume")
            #expect(params["omit_messages"] == .bool(true))
            return live
        }
        #expect(scan.failure == nil)
        #expect(scan.rows.map(\.requestID) == ["question", "command"])
        #expect(scan.rows.allSatisfy { $0.sessionID == "runtime" && $0.profileID == "writer" && $0.gatewayID == "box" })
        #expect(scan.rows.map(\.chatSessionID) == ["stored", "stored"])
        let command = try #require(scan.rows.last?.nativeApproval(in: live))
        #expect(command.canReviewInApp)
        #expect(!command.isPlainCommand, "Missing notification safety metadata must not block in-app review")
    }

    @Test func liveReconciliationClearsAnsweredRequestsButPreservesUnavailableSessionsAndOwners() throws {
        func row(_ request: String, session: String = "answered", gateway: String = "box") throws -> LedgerRow {
            try RequestLedgerClient.decode(try #require(JSONValue.parse("""
                {"ledger_id":"\(gateway)-\(request)","request_id":"\(request)","session_id":"\(session)",
                 "gateway_id":"\(gateway)","profile":"writer","kind":"clarify","state":"open","created_at":1}
                """)))
        }
        let answered = try row("old")
        let offline = try row("offline", session: "unreachable")
        let other = try row("other", gateway: "another-box")
        let snapshot = LedgerSnapshot(open: [answered, offline, other], recent: [], openCount: 3, sources: nil)
        let empty = try #require(JSONValue.parse("""
            {"session_id":"answered","execution_generation":2,"prompts":[]}
            """))
        let reconciled = snapshot.reconciling(source: .init(gatewayID: "box", profileID: "writer"),
                                             sessions: [empty], pending: [])
        #expect(reconciled.open == [offline, other])
        #expect(reconciled.openCount == 2)
        let unknown = snapshot.reconciling(source: .init(gatewayID: "box", profileID: "writer"),
                                          sessions: [.object(["session_id": .string("answered")])], pending: [])
        #expect(unknown.open == snapshot.open, "A successful resume without prompt state is not proof of resolution")
    }

    @Test func liveReconciliationKeepsBoxIdentityAndFillsInTheStoredChatID() throws {
        let boxRow: LedgerRow = try RequestLedgerClient.decode(try #require(JSONValue.parse("""
            {"ledger_id":"box-id","request_id":"question","session_id":"runtime","gateway_id":"box","profile":"writer",
             "kind":"clarify","state":"open","created_at":42}
            """)))
        let live = try #require(JSONValue.parse("""
            {"session_id":"runtime","resumed":"stored","execution_generation":3,"prompts":[
              {"kind":"clarify","prompt_id":"question","execution_generation":3,"question":"Which?"}]}
            """))
        let source = LedgerSource.ID(gatewayID: "box", profileID: "writer")
        let pending = RequestLedgerClient.legacyRows(snapshot: live, sessionID: "stored", source: source)
        let snapshot = LedgerSnapshot(open: [boxRow], recent: [], openCount: 1, sources: nil)
        let reconciled = snapshot.reconciling(source: source, sessions: [live], pending: pending)
        let row = try #require(reconciled.open.first)
        #expect(reconciled.open.count == 1)
        #expect(row.id == boxRow.id)
        #expect(row.createdAt == boxRow.createdAt)
        #expect(row.sessionID == "runtime")
        #expect(row.chatSessionID == "stored")
    }

    @Test func settledBoxRowsDoNotReappearAsSessionRowsWithDifferentLedgerIDs() throws {
        let settled: LedgerRow = try RequestLedgerClient.decode(try #require(JSONValue.parse("""
            {"ledger_id":"box-id","request_id":"question","session_id":"chat","gateway_id":"box","profile":"writer",
             "kind":"clarify","state":"settled","created_at":1}
            """)))
        let live = try #require(JSONValue.parse("""
            {"session_id":"chat","execution_generation":3,"prompts":[
              {"kind":"clarify","prompt_id":"question","execution_generation":3,"question":"Which?","choices":["US"]}]}
            """))
        let source = LedgerSource.ID(gatewayID: "box", profileID: "writer")
        let pending = RequestLedgerClient.legacyRows(snapshot: live, sessionID: "chat", source: source)
        #expect(pending.count == 1)
        #expect(pending.first?.id != settled.id)
        let merged = LedgerSnapshot.merge([
            .init(open: pending, recent: [], openCount: 1, sources: nil),
            .init(open: [], recent: [settled], openCount: 0, sources: nil),
        ])
        #expect(merged.open.isEmpty)
        #expect(merged.openCount == 0)
    }

    @Test func longCanonicalCommandsAreReviewableButEditsAndSensitiveToolsAreNot() throws {
        let command = "cat <<'EOF'\n" + String(repeating: "echo entire_command\n", count: 25) + "EOF"
        let row: LedgerRow = try RequestLedgerClient.decode(try #require(JSONValue.parse("""
            {"request_id":"approval","session_id":"chat","profile":"writer","kind":"approval","state":"open","created_at":1}
            """)))
        func prompt(_ extra: [String: JSONValue]) -> JSONValue {
            .object(["session_id": .string("chat"), "execution_generation": .number(2), "prompts": .array([
                .object(["kind": .string("approval"), "prompt_id": .string("approval"), "execution_generation": .number(2),
                         "command": .string(command), "choices": .array([.string("once"), .string("deny")])].merging(extra) { _, rhs in rhs }),
            ])])
        }
        let approval = try #require(row.nativeApproval(in: prompt([:])))
        #expect(approval.canReviewInApp)
        #expect(approval.command == command)
        #expect(row.nativeApproval(in: prompt(["edit": .object([:])]))?.canReviewInApp == false)
        #expect(row.nativeApproval(in: prompt(["tool_name": .string("memory")]))?.canReviewInApp == false)
        #expect(row.nativeApproval(in: prompt(["tool_name": .string("web_fill")]))?.canReviewInApp == false)
    }

    @Test(arguments: [200, 403, 404])
    func federatedLedgerKeepsTheBackendThatServedIt(pairedStatus: Int) async throws {
        let paired = BackendClient(baseURL: URL(string: "https://box.test:8443")!, credential: nil)
        let configured = BackendClient(baseURL: URL(string: "https://box.test")!, credential: nil)
        let result = try await configured.federatedLedger(preferring: paired) { backend in
            if backend === paired {
                if pairedStatus == 403 { throw BackendClient.Failure.http(403, nil) }
                if pairedStatus == 404 { return nil }
                return LedgerSnapshot(open: [], recent: [], openCount: 0, sources: nil)
            }
            #expect(backend === configured && pairedStatus != 200)
            let row = try JSONDecoder().decode(LedgerRow.self, from: Data("""
                {"ledger_id":"open-1","request_id":"native-1","session_id":"chat","kind":"approval",
                 "profile":"default","state":"open","created_at":1}
                """.utf8))
            return LedgerSnapshot(open: [row], recent: [], openCount: 1, sources: nil)
        }
        let served = try #require(result)
        #expect(served.backend === (pairedStatus == 200 ? paired : configured))
        #expect(served.snapshot.open.map(\.requestID) == (pairedStatus == 200 ? [] : ["native-1"]))
    }

    @Test func theColdOwnerIsIdentifiedWithoutOpeningUnrelatedRosters() async {
        let owner = UUID()
        let selected = UUID()
        let unrelated = UUID()
        let resolved = await LedgerChatOwner.resolve(
            installID: "owner-install", workspaces: [(selected, "selected-install"), (owner, nil), (unrelated, nil)]
        ) { id in
            #expect(id != selected)
            return id == owner ? "owner-install" : "other-install"
        }
        #expect(resolved == owner)
    }

    @Test func ledgerChatOwnerNeverGuessesAnUnreachableOrAmbiguousGateway() async {
        let first = UUID()
        let second = UUID()
        let unreachable = await LedgerChatOwner.resolve(installID: "owner", workspaces: [(first, "other"), (second, nil)]) { id in
            #expect(id == second)
            return nil
        }
        #expect(unreachable == nil)
        let ambiguous = await LedgerChatOwner.resolve(installID: "owner", workspaces: [(first, nil), (second, nil)]) { _ in "owner" }
        #expect(ambiguous == nil)
        let known = await LedgerChatOwner.resolve(installID: "owner", workspaces: [(first, "owner"), (second, nil)]) { _ in
            Issue.record("An already identified owner should not require status reads")
            return nil
        }
        #expect(known == first)
        let empty = await LedgerChatOwner.resolve(installID: "owner", workspaces: []) { _ in
            Issue.record("There is no workspace to connect")
            return nil
        }
        #expect(empty == nil)
    }

    @Test func chatOwnerResolutionRequiresTheExactProfileOnTheRoutedGateway() async throws {
        let client = RequestLedgerClient { method, params in
            #expect(method == "profiles.list")
            #expect(params == ["include_sessions": .bool(false)])
            return .object(["install_id": .string("owner-install"),
                            "profiles": .array([.object(["name": .string("finance")])])])
        }
        #expect(try await client.chatOwnerInstallID(profile: "finance") == "owner-install")
        #expect(try await client.chatOwnerInstallID(profile: "default") == nil)
        #expect(try await client.chatOwnerInstallID(profile: "") == nil)

        let unavailable = RequestLedgerClient { _, _ in throw URLError(.notConnectedToInternet) }
        await #expect(throws: URLError.self) {
            try await unavailable.chatOwnerInstallID(profile: "finance")
        }
    }

    @Test func aMissingRequestNeedsCoverageFromItsOwnLedger() throws {
        let row: LedgerRow = try RequestLedgerClient.decode(try #require(JSONValue.parse("""
            {"request_id":"target","session_id":"chat","gateway_id":"owner","profile":"bot","kind":"approval","state":"open","created_at":2}
            """)))
        func lookup(_ sources: [LedgerSource], open: [LedgerRow] = []) -> LedgerSnapshot.Lookup {
            LedgerSnapshot(open: open, recent: [], openCount: open.count, sources: sources)
                .lookup(gatewayID: "owner", profileID: "bot", sessionID: "chat", requestID: "target")
        }
        let owner = LedgerSource.ID(gatewayID: "owner", profileID: "bot")
        let other = LedgerSource(id: .init(gatewayID: "other", profileID: "bot"), state: .live)
        #expect(lookup([other, .init(id: owner, state: .offline)]) == .unavailable)
        #expect(lookup([other]) == .unavailable)
        #expect(lookup([other, .init(id: owner, state: .live)]) == .notPending)
        #expect(lookup([.init(id: owner, state: .live)], open: [row]) == .pending(row))
    }

    @Test func anExactSettledLedgerRowIsNotPending() throws {
        func lookup(_ state: String, request: String = "target") throws -> LedgerSnapshot.Lookup {
            let row: LedgerRow = try RequestLedgerClient.decode(try #require(JSONValue.parse("""
                {"request_id":"\(request)","session_id":"chat","gateway_id":"owner","profile":"bot",
                 "kind":"approval","state":"\(state)","created_at":2}
                """)))
            return LedgerSnapshot(open: [], recent: [row], openCount: 0, sources: nil)
                .lookup(gatewayID: "owner", profileID: "bot", sessionID: "chat", requestID: "target")
        }
        #expect(try lookup("settled") == .notPending)
        #expect(try lookup("settled", request: "different") == .unavailable)
        #expect(try lookup("unverified") == .unavailable)
    }

    @Test func nativeApprovalUsesCanonicalPromptIdentityAndOfferedChoices() throws {
        let row: LedgerRow = try RequestLedgerClient.decode(try #require(JSONValue.parse("""
            {"request_id":"native-id","session_id":"session-1","profile":"default","kind":"approval","state":"open","created_at":2}
            """)))
        let snapshot = try #require(JSONValue.parse("""
            {"session_id":"session-1","execution_generation":7,"prompts":[
              {"prompt_id":"different","kind":"approval","execution_generation":7,"command":"git status","choices":["deny"]},
              {"prompt_id":"native-id","kind":"approval","execution_generation":7,"command":"git status","choices":["once","deny"]}
            ]}
            """))
        let approval = try #require(row.approval(in: snapshot))
        #expect(approval.id == "native-id")
        #expect(approval.executionGeneration == 7)
        #expect(approval.command == "git status")
        #expect(approval.choices == [.once, .deny])
        #expect(row.nativeApproval(in: snapshot, generation: 7)?.isPlainCommand == false)
        #expect(row.nativeApproval(in: snapshot, generation: 6) == nil)
        #expect(row.legacyApproval(in: snapshot) == nil)

        let prompt = try #require(snapshot["prompts"]?.arrayValue?.last)
        func live(_ session: String, _ generation: Double, _ prompts: [JSONValue]) -> JSONValue {
            .object(["session_id": .string(session), "execution_generation": .number(generation), "prompts": .array(prompts)])
        }
        #expect(row.approval(in: live("wrong-session", 7, [prompt])) == nil)
        #expect(row.approval(in: live("session-1", 6, [prompt])) == nil)
        #expect(row.approval(in: live("session-1", 7.5, [prompt])) == nil)
        #expect(row.approval(in: live("session-1", 7, [prompt, prompt])) == nil)
        #expect(row.approval(in: live("session-1", 7, [])) == nil)
        #expect(row.approval(in: .object(["prompts": .array([prompt])])) == nil)
    }

    @Test func approvalReadsSafetyFromTheExactLiveFrame() throws {
        let row: LedgerRow = try RequestLedgerClient.decode(try #require(JSONValue.parse("""
            {"ledger_id":"target","request_id":"srq-target","profile":"default","kind":"approval","state":"open","created_at":2}
            """)))
        let snapshot = try #require(JSONValue.parse("""
            {"open_requests":[
              {"id":"srq-other","method":"approval","params":{"ledger_id":"target","command":"echo same"}},
              {"id":"srq-target","method":"approval","params":{"command":"echo same","smart_denied":true}}
            ]}
            """))
        let approval = try #require(row.approval(in: snapshot))
        #expect(approval.gatewayRequestID == "srq-target")
        #expect(approval.smartDenied)
        #expect(approval.command == "echo same")
        #expect(row.approval(in: .object([:])) == nil)
    }

    @Test func identicalQuestionsOnlyMatchTheirExactIDs() throws {
        let snapshot = try #require(JSONValue.parse("""
            {"open_requests":[
              {"id":"first","method":"clarify","params":{"questions":[{"qid":"one","question":"Continue?"}]}},
              {"id":"second","method":"clarify","params":{"questions":[{"qid":"two","question":"Continue?"}]}}
            ]}
            """))
        #expect(ExactClarifyAnswer.request(in: snapshot, requestID: "second")?.id == "second")
        #expect(ExactClarifyAnswer.request(in: snapshot, requestID: "expired") == nil)
        #expect(ExactClarifyAnswer.request(in: snapshot, requestID: "") == nil)

        let ledger = try RequestLedgerClient.decode(try #require(JSONValue.parse("""
            {"open":[
              {"ledger_id":"a","request_id":"first","profile":"default","kind":"clarify","state":"open",
               "choices":[{"qid":"one","question":"Continue?"}],"created_at":2},
              {"ledger_id":"b","request_id":"second","profile":"default","kind":"clarify","state":"open",
               "choices":[{"qid":"two","question":"Continue?"}],"created_at":3}],"recent":[],"open_count":2}
            """))) as LedgerSnapshot
        #expect(ExactClarifyAnswer.questions(in: ledger, ledgerID: "b")?.first?["qid"] == .string("two"))
        #expect(ExactClarifyAnswer.questions(in: ledger, ledgerID: "second") == nil)
    }

    @Test func frameClarificationMatchesTheStoredSessionInLegacyResume() throws {
        let row: LedgerRow = try RequestLedgerClient.decode(try #require(JSONValue.parse("""
            {"request_id":"srq-target","session_id":"stored","profile":"default","kind":"clarify","state":"open","created_at":2}
            """)))
        func resume(_ stored: String, _ requestID: String = "srq-target") throws -> JSONValue {
            try #require(JSONValue.parse("""
                {"session_id":"runtime","resumed":"\(stored)","open_requests":[
                  {"id":"\(requestID)","method":"clarify","params":{"questions":[{"qid":"region","question":"Which region?","choices":["US","EU"]}]}}
                ]}
                """))
        }
        let snapshot = try resume("stored")
        #expect(row.frameClarificationChoice(in: snapshot, questionID: "region", shown: "Which region?", answer: "EU")
            == .object(["answers": .object(["region": .string("EU")])]))
        #expect(row.frameClarificationChoice(in: try resume("other"), questionID: "region", shown: "Which region?", answer: "EU") == nil)
        #expect(row.frameClarificationChoice(in: try resume("stored", "srq-other"),
                                             questionID: "region", shown: "Which region?", answer: "EU") == nil)
        #expect(row.frameClarificationChoice(in: snapshot, questionID: "region", shown: "Which region?", answer: "") == nil)
        // A typed answer goes only when the Composer sent it, and never empty.
        #expect(row.frameClarificationChoice(in: snapshot, questionID: "region", shown: "Which region?", answer: "Asia") == nil)
        #expect(row.frameClarificationChoice(in: snapshot, questionID: "region", shown: "Which region?", answer: "Asia",
                                             acceptsTypedAnswer: true)
            == .object(["answers": .object(["region": .string("Asia")])]))
        #expect(row.frameClarificationChoice(in: snapshot, questionID: "region", shown: "Which region?", answer: "  ",
                                             acceptsTypedAnswer: true) == nil)
    }

    private actor Gateway {
        var calls: [[String: JSONValue]] = []
        let identity: JSONValue = .object(["client_id": .string("phone"), "label": .string("iPhone"), "kind": .string("ios")])
        var firstIsOpen = true

        func answer(_ method: String, _ params: [String: JSONValue]) throws -> JSONValue {
            #expect(method == "request.answer")
            calls.append(params)
            #expect(params["profile"] == .string("researcher"))
            if params["id"] == .string("second") || (params["id"] == .string("first") && firstIsOpen) {
                if params["id"] == .string("first") { firstIsOpen = false }
                return .object(["status": .string("ok"), "answered_by": identity])
            }
            throw GatewayRPCError(code: 4065, message: "no longer pending", data: .object([
                "settlement": .object(["ledger_id": .string("first"), "outcome": .string("deny"), "answered_by": identity]),
            ]))
        }
    }

    @Test func repeatedAnswerOnlySettlesTheExactIDAndNamesTheWinner() async throws {
        let gateway = Gateway()
        let client = RequestLedgerClient(transport: { try await gateway.answer($0, $1) })
        let choice = ["choice": JSONValue.string("deny")]
        async let one = client.answer(ledgerID: "first", profile: "researcher", result: choice)
        async let two = client.answer(ledgerID: "first", profile: "researcher", result: choice)
        let answers = try await [one, two]
        let accepted = answers.compactMap { if case .accepted(let identity) = $0 { identity } else { nil } }
        let lost = answers.compactMap { if case .noLongerPending(let settlement) = $0 { settlement } else { nil } }
        #expect(accepted.count == 1)
        #expect(lost.map(\.ledgerID) == ["first"])
        #expect(lost.first?.answeredBy == accepted.first)
        #expect(try await client.answer(ledgerID: "unknown", profile: "researcher", result: choice) == .noLongerPending(nil))
        let called = await gateway.calls
        #expect(called.map { $0["id"] } == [.string("first"), .string("first"), .string("unknown")])
        #expect(called.allSatisfy { $0["result"] == .object(choice) })
        #expect(try await client.answer(ledgerID: "second", profile: "researcher", result: choice) == .accepted(accepted.first))
    }

    @Test func sourceFailureDoesNotHideOtherSourcesOrFallBackOnRefusal() async throws {
        let live = source("live", json: """
            {"open":[
              {"request_id":"ws1","ledger_id":"first","profile":"live","kind":"approval","state":"open","prompt":"Same",
               "session_id":"chat1","created_at":2,"expires_at":55},
              {"request_id":"ws2","ledger_id":"second","profile":"live","kind":"approval","state":"open","prompt":"Same",
               "session_id":"chat2","created_at":3,"expires_at":56}],"recent":[],"open_count":2}
            """)
        let oldID = LedgerSource.ID(gatewayID: "box", profileID: "old")
        let old = source("old", error: GatewayRPCError(code: -32601, message: "Method not found")) {
            let snapshot = try #require(JSONValue.parse("""
                {"open_requests":[{"id":"ws1","method":"approval","params":{"command":"Same"}}]}
                """))
            return RequestLedgerClient.legacyRows(snapshot: snapshot, sessionID: "old chat", source: oldID)
        }
        let privateSource = source("private", error: GatewayRPCError(code: 403, message: "Not authorized"))
        let offline = source("away", error: GatewaySocket.Failure.notConnected)
        let list = try await RequestLedgerClient.snapshot(sources: [live, old, privateSource, offline], federated: { nil })
        #expect(list.openCount == 3)
        #expect(list.open.compactMap(\.ledgerID) == ["first", "second"])
        #expect(list.open.first?.requestID == "ws1")
        #expect(list.open.first?.sessionID == "old chat")
        #expect(list.open.first?.ledgerID == nil)
        #expect(list.open.last?.expiresAt == 56)
        #expect(Dictionary(uniqueKeysWithValues: (list.sources ?? []).compactMap { source in source.profileID.map { ($0, source.state) } }) ==
            ["live": .live, "old": .unsupported, "private": .notAuthorized, "away": .offline])
    }

    @Test func boxSnapshotIsPreferredAndKeepsUnavailableSourcesDistinct() async throws {
        let box = source("box") {
            Issue.record("a covered source must not try legacy snapshots")
            return []
        }
        let snapshot = try await RequestLedgerClient.snapshot(sources: [box], federated: {
            try RequestLedgerClient.decode(try #require(JSONValue.parse("""
                {"open":[],"open_count":0,"recent":[],"sources":[
                  {"gateway_id":"box","profile_id":"box","status":"not_authorized"},
                  {"gateway_id":"remote","profile_id":null,"status":"offline"}]}
                """)))
        })
        #expect(snapshot.sources?.map(\.state) == [.notAuthorized, .offline])
        #expect(snapshot.sources?.last?.profileID == nil)
    }

    @Test func boxHistoryUsesAnOpaqueCursor() throws {
        let page: FederatedLedgerHistory = try RequestLedgerClient.decode(try #require(JSONValue.parse("""
            {"requests":[],"next_before":"eyJib3giOlsxLCJhIl19","sources":[
              {"gateway_id":"box","profile_id":null,"status":"offline"}]}
            """)))
        #expect(page.nextBefore == "eyJib3giOlsxLCJhIl19")
        #expect(page.sources.first?.state == .offline)
    }

    @Test func historyRequestsClosedStatesAndPreservesCursor() async throws {
        let client = RequestLedgerClient { method, params in
            #expect(method == "request.history")
            #expect(params["before"] == .number(20))
            #expect(params["states"] == .array(LedgerHistory.closedStates.map(JSONValue.string)))
            return try #require(JSONValue.parse("""
                {"requests":[{"request_id":"old","ledger_id":"old-id","profile":"test","kind":"clarify",
                "state":"lost_on_restart","created_at":10}],"next_before":10}
                """))
        }
        let page = try await client.history(profile: "test", gatewayID: "box", before: 20)
        #expect(page.nextBefore == 10)
        #expect(page.requests.first?.state == "lost_on_restart")
        #expect(page.requests.first?.answeredBy == nil)
    }

    private func source(
        _ profile: String, json: String? = nil, error: (any Error)? = nil,
        legacy: @escaping @Sendable () async throws -> [LedgerRow] = {
            Issue.record("only an unsupported method should fall back")
            return []
        }
    ) -> RequestLedgerClient.Source {
        .init(id: .init(gatewayID: "box", profileID: profile), client: .init { method, params in
            #expect(method == "request.list")
            #expect(params["profile"] == .string(profile))
            if let error { throw error }
            return try #require(json.flatMap(JSONValue.parse))
        }, legacy: legacy)
    }
}
