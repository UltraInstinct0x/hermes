import XCTest

/// The request card above the composer is never wider than the screen (`docs/quick-actions.md` §1):
/// a two-question clarify whose first answer is long, answered, then "Question 2 of 2" checked
/// element by element against the window. The answer's one-line summary, laid out at its own
/// width, once made the whole bottom bar wider than the screen, clipped on both sides. Start the
/// mock first: `python3 -I Tools/mock-hermes/backend.py --port 19119 --gateway-port 18642`.
/// Run it on the smallest iPhone, a large one and an iPad.
final class RequestCardUITests: XCTestCase {
    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    func testOpeningARequestLinkDismissesSettingsAndShowsNeedsYou() async throws {
        let app = try await launch(["-HERMES_OPEN", "settings"])
        let settings = app.navigationBars["Settings"]
        XCTAssertTrue(settings.waitForExistence(timeout: 10))

        app.open(try XCTUnwrap(URL(string: "hermesneo://requests")))

        XCTAssertTrue(settings.waitForNonExistence(timeout: 10))
        let filter = app.buttons["inbox.filter"].firstMatch
        XCTAssertTrue(filter.waitForExistence(timeout: 10))
        XCTAssertTrue((filter.value as? String)?.contains("Needs You") == true)
    }

    @MainActor
    func testSettledRequestLinkStillOpensOwningChatAfterRelaunch() async throws {
        _ = try await seedNeedsYouRequests([("writer", "Release draft", "approve")])
        let app = try await showNeedsYou()
        let card = app.cells.containing(.staticText, identifier: "Release draft").firstMatch
        XCTAssertTrue(card.buttons["needsYou.expand"].waitForExistence(timeout: 25))
        card.buttons["needsYou.expand"].tap()
        let deny = card.buttons["needsYou.deny"]
        XCTAssertTrue(deny.waitForExistence(timeout: 25))
        deny.tap()
        XCTAssertTrue(card.waitForNonExistence(timeout: 20))
        let ledger = try await federatedLedger()
        let settled = try XCTUnwrap(ledger["recent"]?.first { ($0["profile_id"] as? String ?? $0["profile"] as? String) == "writer" })
        XCTAssertEqual(settled["state"] as? String, "settled")
        var link = URLComponents()
        link.scheme = "hermesneo"
        link.host = "request-lookup"
        link.queryItems = [
            URLQueryItem(name: "key", value: try XCTUnwrap(settled["gateway_id"] as? String) + "::writer"),
            URLQueryItem(name: "request", value: try XCTUnwrap(settled["request_id"] as? String)),
        ]
        app.terminate()
        let relaunched = try await launch(["-HERMES_OPEN", "settings"])
        XCTAssertTrue(relaunched.navigationBars["Settings"].waitForExistence(timeout: 10))
        relaunched.open(try XCTUnwrap(link.url))
        XCTAssertTrue(relaunched.navigationBars["Release draft"].waitForExistence(timeout: 30), "A settled notification opens its chat, not Needs You")
        XCTAssertFalse(relaunched.buttons["needsYou.allow"].exists)
        XCTAssertFalse(relaunched.descendants(matching: .any)["requestCard"].exists)
        relaunched.terminate()
    }

    @MainActor
    func testNeedsYouEmptyStateKeepsHistoryBelowAtAccessibilitySizes() async throws {
        let stopped = try await mock("stop-turns", [:])
        XCTAssertEqual(stopped, 200)
        let cleared = try await mock("ledger-source", ["clear_settled": true])
        XCTAssertEqual(cleared, 200)
        let ledger = try await federatedLedger()
        XCTAssertEqual(ledger["open"]?.count, 0)
        XCTAssertEqual(ledger["recent"]?.count, 0)

        for size in ["AccessibilityMedium", "AccessibilityLarge", "AccessibilityExtraLarge",
                     "AccessibilityExtraExtraLarge", "AccessibilityExtraExtraExtraLarge"] {
            for appearance in ["light", "dark"] {
                let app = try await showNeedsYou([
                    "-UIPreferredContentSizeCategoryName", "UICTContentSizeCategory\(size)",
                    "-appearance", appearance,
                ])
                let empty = app.descendants(matching: .any)["needsYou.empty"].firstMatch
                XCTAssertTrue(empty.waitForExistence(timeout: 20))
                XCTAssertTrue(empty.label.contains("Nothing needs you"))
                XCTAssertTrue(empty.label.contains("Hermes isn’t waiting on you in any chat."))
                let history = app.buttons["Load Earlier"]
                for _ in 0..<8 where !history.isHittable { app.swipeUp() }
                XCTAssertTrue(history.isHittable, "History must remain reachable at \(size)")
                XCTAssertLessThanOrEqual(empty.frame.maxY, history.frame.minY,
                                         "Empty message must not overlap history at \(size)")
                let earlier = app.staticTexts["Earlier"]
                XCTAssertTrue(earlier.exists)
                XCTAssertLessThanOrEqual(empty.frame.maxY, earlier.frame.minY)
                attachScreenshot("needs-you-empty-\(size)-\(appearance)")
                history.tap()
                XCTAssertTrue(history.waitForNonExistence(timeout: 10), "Empty history should finish paging")
                XCTAssertTrue(empty.exists)
                app.terminate()
            }
        }
    }

    @MainActor
    func testNeedsYouAcrossChatsBeforeAnswering() async throws {
        _ = try await seedNeedsYouApprovals()
        for appearance in ["light", "dark"] {
            let app = try await showNeedsYou(["-appearance", appearance])
            for (bot, chat) in [("Ops", "Build log"), ("Ada", "Release draft")] {
                let card = app.cells.containing(.staticText, identifier: chat).firstMatch
                let expand = card.buttons["needsYou.expand"]
                XCTAssertTrue(expand.waitForExistence(timeout: 25))
                XCTAssertFalse(card.buttons["needsYou.allow"].exists, "Collapsed cards must not offer an answer")
                expand.tap()
                XCTAssertTrue(card.buttons["needsYou.deny"].waitForExistence(timeout: 25))
                XCTAssertTrue(card.buttons["needsYou.allow"].exists)
                XCTAssertTrue(card.staticTexts[bot].exists)
            }
            let approvals = app.staticTexts.matching(identifier: "needsYou.request")
                .matching(NSPredicate(format: "label == 'Approval'"))
            XCTAssertEqual(approvals.count, 2, "The two open approvals should only appear under Needs You")
            XCTAssertFalse(app.staticTexts["Waiting for your approval"].exists)
            attachScreenshot("needs-you-before-answering-\(appearance)")
            for expand in app.buttons.matching(identifier: "needsYou.expand").allElementsBoundByIndex {
                expand.tap()
            }
            let loadEarlier = app.buttons["Load Earlier"]
            for _ in 0..<8 where !loadEarlier.isHittable { app.swipeUp() }
            XCTAssertTrue(loadEarlier.waitForExistence(timeout: 10))
            loadEarlier.tap()
            let ready = NSPredicate(format: "exists == false OR enabled == true")
            await fulfillment(of: [XCTNSPredicateExpectation(predicate: ready, object: loadEarlier)], timeout: 10)
            app.swipeDown()
            XCTAssertEqual(approvals.count, 2, "History paging must not add open approvals to Earlier")
        }
    }

    @MainActor
    func testNeedsYouDeniesOnlyTheSelectedUnattachedRequest() async throws {
        try await answerOnlySelectedApproval(action: "deny", screenshot: "needs-you-answer-receipt")
    }

    @MainActor
    func testNeedsYouAllowsOnlyTheSelectedUnattachedRequest() async throws {
        try await answerOnlySelectedApproval(action: "allow", screenshot: "needs-you-approve-receipt")
    }

    @MainActor
    func testNeedsYouFlaggedApprovalKeepsItsWarningAndExplicitOverride() async throws {
        _ = try await seedNeedsYouApprovals(flagged: true)
        let app = try await showNeedsYou()
        let safe = app.cells.containing(.staticText, identifier: "Release draft").firstMatch
        let flagged = app.cells.containing(.staticText, identifier: "Release review").firstMatch
        XCTAssertTrue(safe.buttons["needsYou.expand"].waitForExistence(timeout: 25))
        safe.buttons["needsYou.expand"].tap()
        XCTAssertTrue(safe.buttons["needsYou.allow"].waitForExistence(timeout: 25))
        flagged.buttons["needsYou.expand"].tap()
        XCTAssertTrue(flagged.buttons["Open Chat"].waitForExistence(timeout: 25))
        XCTAssertTrue(flagged.staticTexts["Ada"].exists)
        XCTAssertTrue(flagged.buttons["needsYou.allow"].exists)
        XCTAssertTrue(flagged.buttons["needsYou.allow"].label.contains("Run Once Anyway"))
        XCTAssertTrue(flagged.buttons["needsYou.deny"].exists)
        XCTAssertTrue(flagged.staticTexts["Hermes's safety check flagged this command"].exists)
        flagged.buttons["needsYou.deny"].tap()
        XCTAssertTrue(flagged.waitForNonExistence(timeout: 15))
    }

    @MainActor
    private func answerOnlySelectedApproval(action: String, screenshot: String) async throws {
        let sessions = try await seedNeedsYouApprovals()
        let app = try await showNeedsYou()
        let selectedCard = app.cells.containing(.staticText, identifier: "Release draft").firstMatch
        let otherCard = app.cells.containing(.staticText, identifier: "Build log").firstMatch
        XCTAssertTrue(selectedCard.buttons["needsYou.expand"].waitForExistence(timeout: 25))
        selectedCard.buttons["needsYou.expand"].tap()
        XCTAssertTrue(otherCard.buttons["needsYou.expand"].waitForExistence(timeout: 25))
        otherCard.buttons["needsYou.expand"].tap()
        let selected = selectedCard.buttons["needsYou.\(action)"]
        let other = otherCard.buttons["needsYou.\(action)"]
        XCTAssertTrue(selected.waitForExistence(timeout: 25))
        XCTAssertTrue(other.waitForExistence(timeout: 25))

        let before = try await federatedLedger()
        func ledgerID(_ profile: String) throws -> String {
            try XCTUnwrap(before["open"]?.first { ($0["session_id"] as? String) == sessions[profile] }?["ledger_id"] as? String)
        }
        let selectedID = try ledgerID("writer")
        let otherID = try ledgerID("ops")
        XCTAssertNotEqual(selectedID, otherID)

        selected.tap()
        XCTAssertTrue(selected.waitForNonExistence(timeout: 20))
        XCTAssertTrue(other.exists)
        XCTAssertTrue(selectedCard.waitForNonExistence(timeout: 10), "Answered requests leave the active feed immediately")
        let after = try await federatedLedger()
        XCTAssertTrue(after["open"]?.contains { ($0["ledger_id"] as? String) == otherID } == true)
        XCTAssertFalse(after["open"]?.contains { ($0["ledger_id"] as? String) == selectedID } == true)
        let settled = try XCTUnwrap(after["recent"]?.first { ($0["ledger_id"] as? String) == selectedID })
        XCTAssertEqual(settled["state"] as? String, "settled")
        XCTAssertNil(settled["answered_by"])
        attachScreenshot(screenshot)
    }

    @MainActor
    private func seedNeedsYouApprovals(flagged: Bool = false) async throws -> [String: String] {
        try await seedNeedsYouRequests(flagged
            ? [("writer", "Release draft", "approve"), ("writer", "Release review", "approve flagged")]
            : [("ops", "Build log", "approve"), ("writer", "Release draft", "approve")])
    }

    @MainActor
    func testNeedsYouClarifyChoiceAnswersOnlySelectedProfileInBothTabs() async throws {
        for bots in [false, true] {
            let sessions = try await seedNeedsYouRequests([
                ("ops", "Build question", "clarify dose"), ("writer", "Release question", "clarify dose"),
            ])
            let app = try await showNeedsYou(bots: bots)
            let selected = app.cells.containing(.staticText, identifier: "Release question").firstMatch
            let other = app.cells.containing(.staticText, identifier: "Build question").firstMatch
            XCTAssertTrue(selected.buttons["needsYou.expand"].waitForExistence(timeout: 25))
            XCTAssertFalse(selected.buttons["needsYou.choice"].exists)
            selected.buttons["needsYou.expand"].tap()
            let pick = selected.buttons.matching(NSPredicate(format: "label BEGINSWITH '1 with breakfast'")).firstMatch
            XCTAssertTrue(pick.waitForExistence(timeout: 25))
            XCTAssertTrue(selected.buttons["needsYou.typeAnswer"].exists)
            selected.buttons["needsYou.expand"].tap()
            XCTAssertFalse(pick.exists, "Tapping again must collapse without answering")
            let before = try await federatedLedger()
            XCTAssertEqual(before["open"]?.count, 2)
            selected.buttons["needsYou.expand"].tap()
            pick.tap()
            XCTAssertTrue(selected.buttons["needsYou.expand"].waitForNonExistence(timeout: 20))
            XCTAssertTrue(other.exists)
            let after = try await federatedLedger()
            XCTAssertTrue(after["open"]?.contains { ($0["session_id"] as? String) == sessions["ops"] } == true)
            XCTAssertFalse(after["open"]?.contains { ($0["session_id"] as? String) == sessions["writer"] } == true)
            app.terminate()
        }
    }

    @MainActor
    func testNeedsYouClarifyCustomAnswerOpensOwningChat() async throws {
        for native in [false, true] {
            let message = native ? "native clarify" : "clarify dose"
            _ = try await seedNeedsYouRequests([("writer", "Release question", message)], native: native)
            let app = try await showNeedsYou(bots: true)
            let card = app.cells.containing(.staticText, identifier: "Release question").firstMatch
            XCTAssertTrue(card.buttons["needsYou.expand"].waitForExistence(timeout: 25))
            card.buttons["needsYou.expand"].tap()
            XCTAssertTrue(card.buttons["needsYou.typeAnswer"].waitForExistence(timeout: 25))
            card.buttons["needsYou.typeAnswer"].tap()
            XCTAssertTrue(card.waitForNonExistence(timeout: 15))
            let request = app.descendants(matching: .any)["requestCard"].firstMatch
            let nativeWeekly = app.buttons["Weekly"].firstMatch
            let nativeMonthly = app.buttons["Monthly"].firstMatch
            if native {
                // A native ledger overlay mounts ClarifyCard directly, without RequestCard's identifier.
                XCTAssertTrue(nativeWeekly.waitForExistence(timeout: 20))
                XCTAssertTrue(nativeMonthly.exists)
                XCTAssertTrue(app.staticTexts["Which report should I open?"].exists)
            } else {
                XCTAssertTrue(request.waitForExistence(timeout: 20))
                XCTAssertTrue(element(app, "label CONTAINS 'Release question'").exists)
            }
            try type(app, "With lunch")
            app.buttons["Send answer"].tap()
            XCTAssertTrue(request.waitForNonExistence(timeout: 15), "No actionable session copy may remain after the ledger card is answered")
            if native {
                XCTAssertTrue(nativeWeekly.waitForNonExistence(timeout: 15))
                XCTAssertFalse(nativeMonthly.exists)
                XCTAssertTrue(element(app, "label CONTAINS 'You answered: With lunch'").waitForExistence(timeout: 15))
                XCTAssertFalse(request.exists)
                XCTAssertFalse(nativeWeekly.exists)
                XCTAssertFalse(nativeMonthly.exists)
            }
            app.terminate()
            let refreshed = try await showNeedsYou(bots: true)
            XCTAssertTrue(refreshed.descendants(matching: .any)["bots.filter.empty"].firstMatch.waitForExistence(timeout: 25))
            XCTAssertFalse(refreshed.buttons["needsYou.typeAnswer"].exists)
            refreshed.terminate()
        }
    }

    @MainActor
    func testNeedsYouDiscoversAndReviewsCanonicalLongCommandsInBothAppearances() async throws {
        for appearance in ["light", "dark"] {
            _ = try await seedNeedsYouRequests([("writer", "Long script review", "native approve script")], native: true)
            let app = try await showNeedsYou(["-appearance", appearance])
            let card = app.cells.containing(.staticText, identifier: "Long script review").firstMatch
            XCTAssertTrue(card.buttons["needsYou.expand"].waitForExistence(timeout: 30), "Native request must appear without opening chat")
            card.buttons["needsYou.expand"].tap()
            let command = card.staticTexts["needsYou.command"]
            XCTAssertTrue(command.waitForExistence(timeout: 25))
            XCTAssertTrue(command.label.hasSuffix("hermes -p fitness config set command_allowlist '[]'"), "The heredoc's end must not be clipped")
            XCTAssertGreaterThan(command.label.count, 240)
            attachScreenshot("needs-you-long-script-\(appearance)")
            let allow = card.buttons["needsYou.allow"]
            for _ in 0..<16 where !allow.isHittable { app.swipeUp() }
            XCTAssertTrue(allow.isHittable, "Full command review must lead to the inline actions")
            XCTAssertTrue(card.buttons["needsYou.deny"].exists)
            XCTAssertFalse(app.buttons["Check Again"].exists, "No per-profile diagnostic wall belongs under the cards")
            attachScreenshot("needs-you-long-script-actions-\(appearance)")
            card.buttons["needsYou.deny"].tap()
            XCTAssertTrue(card.waitForNonExistence(timeout: 20))
            app.terminate()
        }
    }

    @MainActor
    private func seedNeedsYouRequests(_ fixtures: [(String, String, String)], native: Bool = false) async throws -> [String: String] {
        let stopped = try await mock("stop-turns", [:])
        XCTAssertEqual(stopped, 200)
        let cleared = try await mock("ledger-source", ["clear_settled": true])
        XCTAssertEqual(cleared, 200)
        let (backend, token) = try await mockBackend()
        var endpoint = try XCTUnwrap(URLComponents(url: backend.appending(path: "api/ws"), resolvingAgainstBaseURL: false))
        endpoint.scheme = "ws"
        endpoint.queryItems = [URLQueryItem(name: "token", value: token)]
        let socket = URLSession.shared.webSocketTask(with: try XCTUnwrap(endpoint.url))
        socket.resume()
        defer { socket.cancel(with: .normalClosure, reason: nil) }

        func call(_ method: String, _ params: [String: Any]) async throws -> [String: Any] {
            let id = UUID().uuidString
            let frame = try JSONSerialization.data(withJSONObject: ["id": id, "jsonrpc": "2.0", "method": method, "params": params])
            try await socket.send(.string(String(decoding: frame, as: UTF8.self)))
            while case .string(let text) = try await socket.receive() {
                let reply = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any])
                if reply["id"] as? String == id { return try XCTUnwrap(reply["result"] as? [String: Any]) }
            }
            throw URLError(.badServerResponse)
        }

        _ = try await call("client.capabilities", ["server_requests": true])
        var sessions: [String: String] = [:]
        for (profile, title, prompt) in fixtures {
            let chat = try await call("session.create", ["profile": profile, "title": title])
            let runtime = try XCTUnwrap(chat["session_id"] as? String)
            let stored = try XCTUnwrap(chat["stored_session_id"] as? String)
            sessions[profile] = stored
            // Legacy fixtures use server requests even when the mock has session authority.
            _ = try await call("prompt.submit", [
                "session_id": runtime, "profile": profile, "submission_id": UUID().uuidString,
                "text": prompt + (native ? "" : " older"),
            ])
            if native {
                var pending: [String: Any]?
                for _ in 0..<25 where pending == nil {
                    let resume = try await call("session.resume", ["session_id": stored, "profile": profile, "omit_messages": true])
                    if resume["session_id"] as? String == stored {
                        pending = (resume["prompts"] as? [[String: Any]])?.first
                    }
                    if pending == nil { try await Task.sleep(for: .milliseconds(200)) }
                }
                let request = try XCTUnwrap(pending, "Canonical pending prompt must exist before launching the app")
                XCTAssertNotNil(request["prompt_id"] as? String)
                XCTAssertNotNil(request["execution_generation"] as? Int)
                XCTAssertNil(request["smart_denied"])
                XCTAssertNil(request["tool_name"])
            }
        }
        return sessions
    }

    @MainActor
    private func federatedLedger() async throws -> [String: [[String: Any]]] {
        let (backend, token) = try await mockBackend()
        var request = URLRequest(url: backend.appending(path: "bff/ledger"))
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        let (data, response) = try await URLSession.shared.data(for: request)
        XCTAssertEqual((response as? HTTPURLResponse)?.statusCode, 200)
        let snapshot = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        return ["open": try XCTUnwrap(snapshot["open"] as? [[String: Any]]),
                "recent": try XCTUnwrap(snapshot["recent"] as? [[String: Any]])]
    }

    @MainActor
    private func showNeedsYou(_ arguments: [String] = [], bots: Bool = false) async throws -> XCUIApplication {
        let app = try await launch(["-HERMES_OPEN", "bots"] + arguments)
        let chats = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Chats'")).firstMatch
        if !chats.isHittable {
            let back = app.navigationBars.buttons.element(boundBy: 0)
            XCTAssertTrue(back.waitForExistence(timeout: 10), "no back button on the Bots page")
            back.tap()
        }
        XCTAssertTrue(chats.waitForExistence(timeout: 30), "sidebar did not open")
        if bots { app.buttons["Bots"].firstMatch.tap() } else { chats.tap() }
        let filter = app.buttons["inbox.filter"].firstMatch
        XCTAssertTrue(filter.waitForExistence(timeout: 30))
        filter.tap()
        element(app, "label BEGINSWITH 'Needs You'").tap()
        return app
    }

    @MainActor
    private func attachScreenshot(_ name: String) {
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    @MainActor
    func testALongAnswerKeepsTheNextQuestionOnScreen() async throws {
        let app = try await launch(["-HERMES_OPEN", "bot:researcher", "-HERMES_SEND_HERE", "clarify pair", "-HERMES_SEND_HERE_AFTER", "4"])
        XCTAssertTrue(element(app, "label BEGINSWITH 'Question 1 of 2'").waitForExistence(timeout: 60), "no clarify card")
        try expectOnScreen(app, "question 1")

        let pick = choice(app, "Yes—Gmail")
        XCTAssertTrue(pick.waitForExistence(timeout: 5), "no long pick")
        pick.tap()
        app.buttons["Next"].tap()
        XCTAssertTrue(element(app, "label BEGINSWITH 'Question 2 of 2'").waitForExistence(timeout: 10), "didn't move to question 2")
        // The card moves in with a blur; measure where it settles.
        try await Task.sleep(for: .seconds(1))
        try expectOnScreen(app, "question 2")
        let card = app.descendants(matching: .any)["requestCard"]
        XCTAssertTrue(card.descendants(matching: .any).matching(NSPredicate(format: "label BEGINSWITH 'Which Google Workspace'")).firstMatch.exists, "no summary of the first answer")

        // Answered, the card goes.
        choice(app, "No or not sure").tap()
        app.buttons["Send"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["requestCard"].waitForNonExistence(timeout: 10), "the card stayed")
    }

    /// The answers stay next to the questions, once (`docs/quick-actions.md` §1): after the turn,
    /// and after a relaunch reads the chat back from what Hermes stored. The chat keeps the same
    /// answers from earlier runs, so this looks only below the newest message, the turn it sent.
    @MainActor
    func testAnswersStayNextToTheQuestionsAfterARelaunch() async throws {
        var app = try await launch(["-HERMES_OPEN", "bot:researcher", "-HERMES_SEND_HERE", "clarify pair", "-HERMES_SEND_HERE_AFTER", "4"])
        XCTAssertTrue(element(app, "label BEGINSWITH 'Question 1 of 2'").waitForExistence(timeout: 60), "no clarify card")
        let answered = { (label: String) in label.contains("You picked Yes—Gmail") && label.contains("You picked No or not sure") }
        choice(app, "Yes—Gmail").tap()
        app.buttons["Next"].tap()
        XCTAssertTrue(element(app, "label BEGINSWITH 'Question 2 of 2'").waitForExistence(timeout: 10), "didn't move to question 2")
        choice(app, "No or not sure").tap()
        app.buttons["Send"].tap()

        try expectOneItemInTheNewestTurn(app, holding: answered, timeout: 20, "after the turn")

        app.terminate()
        app = try await launch(["-HERMES_OPEN", "bot:researcher"])
        try expectOneItemInTheNewestTurn(app, holding: answered, timeout: 30, "after a relaunch")
    }

    /// The answered questions in landscape, the iPad's other orientation (`docs/quick-actions.md`
    /// §1): the settled item stays inside the window, with a screenshot to look at.
    @MainActor
    func testAnswersStayInsideTheWindowInLandscape() async throws {
        try XCTSkipUnless(UIDevice.current.userInterfaceIdiom == .pad, "landscape is checked on iPad")
        XCUIDevice.shared.orientation = .landscapeLeft
        addTeardownBlock { @MainActor in XCUIDevice.shared.orientation = .portrait }
        let app = try await launch(["-HERMES_OPEN", "bot:researcher", "-HERMES_SEND_HERE", "clarify pair", "-HERMES_SEND_HERE_AFTER", "4"])
        XCTAssertTrue(element(app, "label BEGINSWITH 'Question 1 of 2'").waitForExistence(timeout: 60), "no clarify card")
        try expectOnScreen(app, "landscape question 1")
        choice(app, "Yes—Gmail").tap()
        app.buttons["Next"].tap()
        XCTAssertTrue(element(app, "label BEGINSWITH 'Question 2 of 2'").waitForExistence(timeout: 10), "didn't move to question 2")
        choice(app, "No or not sure").tap()
        app.buttons["Send"].tap()

        // Earlier tests leave answered turns in the same chat: measure the newest one.
        try expectOneItemInTheNewestTurn(app, holding: { $0.contains("asked 2 questions") && $0.contains("You picked No or not sure") },
                                         timeout: 20, "after the turn")
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = "settled-questions-landscape"
        attachment.lifetime = .keepAlways
        add(attachment)
        let window = app.windows.firstMatch.frame.insetBy(dx: -0.5, dy: -0.5)
        XCTAssertGreaterThan(window.width, window.height, "the window isn't in landscape (\(window))")
        let settled = itemsInTheNewestTurn(app)
        XCTAssertEqual(settled.count, 1, "not one answered item in the newest turn: \(settled.map(\.label))")
        let frame = try XCTUnwrap(settled.first).frame
        XCTAssertTrue(window.contains(frame), "the answers are \(frame), the window \(window)")
    }

    /// The composer answers each step of the card in landscape, the iPad's other orientation
    /// (`docs/quick-actions.md` §1 and §7): Send reads "Send answer", saves step 1 and moves the card
    /// to step 2, and the last step sends both answers. Screenshots to look at.
    @MainActor
    func testTheComposerAnswersEachStepInLandscape() async throws {
        try XCTSkipUnless(UIDevice.current.userInterfaceIdiom == .pad, "landscape is checked on iPad")
        XCUIDevice.shared.orientation = .landscapeLeft
        addTeardownBlock { @MainActor in XCUIDevice.shared.orientation = .portrait }
        let app = try await launch(["-HERMES_OPEN", "bot:researcher", "-HERMES_SEND_HERE", "clarify pair", "-HERMES_SEND_HERE_AFTER", "4"])
        XCTAssertTrue(element(app, "label BEGINSWITH 'Question 1 of 2'").waitForExistence(timeout: 60), "no clarify card")
        let window = app.windows.firstMatch.frame
        XCTAssertGreaterThan(window.width, window.height, "the window isn't in landscape (\(window))")

        try type(app, "Somewhere near the river")
        let send = app.buttons["Send answer"]
        XCTAssertTrue(send.waitForExistence(timeout: 5), "Send doesn't answer the step")
        keep("composer-answer-landscape-step-1")
        send.tap()
        XCTAssertTrue(element(app, "label BEGINSWITH 'Question 2 of 2'").waitForExistence(timeout: 10), "the composer didn't save step 1")
        // A wide window keeps the whole card up while typing (`RequestDock.docks`), so the saved
        // step shows on the card itself rather than as the dock's "Answer saved.".
        let saved = element(app, "label BEGINSWITH 'Answered, ' AND label ENDSWITH ': Somewhere near the river'")
        XCTAssertTrue(saved.waitForExistence(timeout: 5), "the card doesn't keep step 1's answer")
        try await Task.sleep(for: .seconds(1))
        keep("composer-answer-landscape-step-2")
        // Under the keyboard the card scrolls in the room above the composer: its foot stays in the window.
        let card = app.descendants(matching: .any)["requestCard"]
        XCTAssertTrue(card.frame.maxY <= window.maxY + 0.5 && window.intersects(card.frame), "the card is \(card.frame), the window \(window)")

        try type(app, "Under 150")
        XCTAssertTrue(send.waitForExistence(timeout: 5), "Send doesn't answer the last step")
        send.tap()
        XCTAssertTrue(app.descendants(matching: .any)["requestCard"].waitForNonExistence(timeout: 10), "the card stayed")
        try expectOneItemInTheNewestTurn(app, holding: { $0.contains("Somewhere near the river") && $0.contains("Under 150") },
                                         timeout: 20, "after the composer answered")
        keep("composer-answer-landscape-answered")
    }

    /// A secret is answered only on its card (`docs/quick-actions.md` §7): in landscape, words in the
    /// composer show the strip that says they go as a message, read as two sentences, inside the
    /// window, and Send doesn't answer.
    @MainActor
    func testASecretAskSaysTheWordsGoAsAMessageInLandscape() async throws {
        try XCTSkipUnless(UIDevice.current.userInterfaceIdiom == .pad, "landscape is checked on iPad")
        XCUIDevice.shared.orientation = .landscapeLeft
        addTeardownBlock { @MainActor in XCUIDevice.shared.orientation = .portrait }
        // Secrets are asked in a Hermes chat over the backend socket.
        let app = try await launch(["-HERMES_SEND", "secret please"])
        XCTAssertTrue(app.descendants(matching: .any)["requestCard"].waitForExistence(timeout: 60), "no secret card")
        let strip = element(app, "label == 'Sends as a message. Answer on the card.'")
        XCTAssertFalse(strip.exists, "the strip shows before anything is typed")
        try type(app, "Which key is this?")
        XCTAssertTrue(strip.waitForExistence(timeout: 5), "no strip saying the words go as a message")
        let window = app.windows.firstMatch.frame.insetBy(dx: -0.5, dy: -0.5)
        XCTAssertGreaterThan(window.width, window.height, "the window isn't in landscape (\(window))")
        XCTAssertTrue(window.contains(strip.frame), "the strip is \(strip.frame), the window \(window)")
        XCTAssertFalse(app.buttons["Send answer"].exists, "Send would answer a secret from the composer")
        keep("composer-secret-landscape")
    }

    /// Answered on another device (`docs/quick-actions.md` §1): Hermes tells no one else, so this
    /// device finds out as the chat moves on and takes the card down. "Answered on another device"
    /// takes its place, then gives way to the answer Hermes stored: one answer, never two.
    @MainActor
    func testACardAnsweredElsewhereGoes() async throws {
        let app = try await launch(["-HERMES_OPEN", "bot:researcher", "-HERMES_SEND_HERE", "clarify pair", "-HERMES_SEND_HERE_AFTER", "4"])
        XCTAssertTrue(element(app, "label BEGINSWITH 'Question 1 of 2'").waitForExistence(timeout: 60), "no clarify card")
        try await answerElsewhere("clarify")
        XCTAssertTrue(app.descendants(matching: .any)["requestCard"].waitForNonExistence(timeout: 10), "the card stayed")
        try expectOneItemInTheNewestTurn(app, holding: { $0.contains("You picked") }, timeout: 30, "once read back")
        XCTAssertFalse(element(app, "label CONTAINS 'Answered on another device'").exists, "the receipt stayed next to the stored answer")
    }

    /// Answered on another device while Hermes is still saving the turn (`docs/chat.md` §2): the
    /// turn ends before any of it is stored ("held save" in the mock, as a busy database does), so
    /// the chat keeps it on screen and reads the chat again until the stored copy is whole. The
    /// answer stays under its question at every read, then gives way to the stored one.
    @MainActor
    func testAnAnswerStaysWhileHermesIsStillSaving() async throws {
        let message = "clarify pair held save"
        let app = try await launch(["-HERMES_OPEN", "bot:researcher", "-HERMES_SEND_HERE", message, "-HERMES_SEND_HERE_AFTER", "4"])
        XCTAssertTrue(element(app, "label BEGINSWITH 'Question 1 of 2'").waitForExistence(timeout: 60), "no clarify card")
        try await answerElsewhere("clarify")
        XCTAssertTrue(app.descendants(matching: .any)["requestCard"].waitForNonExistence(timeout: 10), "the card stayed")
        // The mock writes the turn 10 s after it ends: look every few seconds through that time.
        // Until then the answer is the one made here; once saved, the stored one.
        let answered = { (label: String) in label.contains("Answered on another device") || label.contains("You picked") }
        for look in 1...6 {
            try expectOneItemInTheNewestTurn(app, message: message, holding: answered, timeout: 4, "at look \(look)")
            try await Task.sleep(for: .seconds(3))
        }
        try expectOneItemInTheNewestTurn(app, message: message, holding: { $0.contains("You picked") }, timeout: 20, "once saved")
        XCTAssertFalse(element(app, "label CONTAINS 'Answered on another device'").exists, "the receipt stayed next to the stored answer")
    }

    @MainActor
    func testOpeningASettledClarificationLinkShowsAReceiptNotAnError() async throws {
        let app = try await launch(["-HERMES_OPEN", "bot:researcher", "-HERMES_SEND_HERE", "clarify pair", "-HERMES_SEND_HERE_AFTER", "4"])
        XCTAssertTrue(element(app, "label BEGINSWITH 'Question 1 of 2'").waitForExistence(timeout: 60))
        let ledger = try await federatedLedger()
        let row = try XCTUnwrap(ledger["open"]?.first {
            ($0["profile_id"] as? String) == "researcher" && ($0["kind"] as? String) == "clarify"
        })
        let ledgerID = try XCTUnwrap(row["ledger_id"] as? String)
        let status = try await mock("answer-elsewhere", ["ledger_id": ledgerID])
        XCTAssertEqual(status, 200)
        XCTAssertTrue(app.descendants(matching: .any)["requestCard"].waitForNonExistence(timeout: 10))

        var link = URLComponents()
        link.scheme = "hermesneo"
        link.host = "request-card"
        link.queryItems = try [("key", "bot_key"), ("request", "request_id"), ("session", "session_id")].map { name, field in
            URLQueryItem(name: name, value: try XCTUnwrap(row[field] as? String))
        }
        app.open(try XCTUnwrap(link.url))

        XCTAssertTrue(app.staticTexts["No longer waiting"].waitForExistence(timeout: 10))
        XCTAssertFalse(element(app, "label CONTAINS \"Hermes sent a response this app doesn't understand\"").exists)
    }

    /// Away while another device answered: coming back, the card is gone.
    @MainActor
    func testACardAnsweredWhileAwayIsGoneOnReturn() async throws {
        let app = try await launch(["-HERMES_OPEN", "bot:researcher", "-HERMES_SEND_HERE", "clarify pair", "-HERMES_SEND_HERE_AFTER", "4"])
        XCTAssertTrue(element(app, "label BEGINSWITH 'Question 1 of 2'").waitForExistence(timeout: 60), "no clarify card")
        XCUIDevice.shared.press(.home)
        try await Task.sleep(for: .seconds(20))
        try await answerElsewhere("clarify")
        try await Task.sleep(for: .seconds(3))
        app.activate()
        XCTAssertTrue(app.descendants(matching: .any)["requestCard"].waitForNonExistence(timeout: 15), "the card was still there on return")
    }

    // MARK: Helpers

    /// Types `text` into the composer.
    @MainActor
    private func type(_ app: XCUIApplication, _ text: String) throws {
        let composer = app.textViews.firstMatch.exists ? app.textViews.firstMatch : app.textFields.firstMatch
        XCTAssertTrue(composer.waitForExistence(timeout: 5), "no composer")
        composer.tap()
        composer.typeText(text)
    }

    /// A screenshot kept with the result.
    @MainActor
    private func keep(_ name: String) {
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    /// `POST /api/mock/answer-elsewhere`: another device answers the newest open `method`.
    private func answerElsewhere(_ method: String) async throws {
        let status = try await mock("answer-elsewhere", ["method": method])
        XCTAssertEqual(status, 200, "the mock had no open \(method) (restart it after pulling)")
    }

    private func mockBackend() async throws -> (URL, String) {
        let backend = URL(string: (Bundle(for: RequestCardUITests.self).object(forInfoDictionaryKey: "HermesMockBackend") as? String)
            .flatMap { $0.isEmpty ? nil : $0 } ?? "http://127.0.0.1:19119")!
        let (page, _) = try await URLSession.shared.data(from: backend)
        let html = String(decoding: page, as: UTF8.self)
        guard let start = html.range(of: "__HERMES_SESSION_TOKEN__=\"")?.upperBound,
              let end = html[start...].firstIndex(of: "\"") else { throw URLError(.userAuthenticationRequired) }
        return (backend, String(html[start..<end]))
    }

    /// `POST /api/mock/<path>` on the mock backend, with the dashboard's session token; its status.
    private func mock(_ path: String, _ body: [String: Any]) async throws -> Int? {
        let (backend, token) = try await mockBackend()
        var request = URLRequest(url: backend.appending(path: "api/mock/\(path)"))
        request.httpMethod = "POST"
        request.setValue(token, forHTTPHeaderField: "X-Hermes-Session-Token")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONSerialization.data(withJSONObject: body)
        let (_, response) = try await URLSession.shared.data(for: request)
        return (response as? HTTPURLResponse)?.statusCode
    }

    /// Every part of the card, and the composer under it, inside the window (half a point's grace
    /// for rounding), with a screenshot to look at.
    @MainActor
    private func expectOnScreen(_ app: XCUIApplication, _ name: String) throws {
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = "request-card-\(name)"
        attachment.lifetime = .keepAlways
        add(attachment)

        let window = app.windows.firstMatch.frame.insetBy(dx: -0.5, dy: -0.5)
        let card = app.descendants(matching: .any)["requestCard"]
        XCTAssertTrue(card.waitForExistence(timeout: 5), "no request card")
        XCTAssertTrue(window.contains(card.frame), "the card is \(card.frame), the window \(window)")
        var outside: [String] = []
        func walk(_ node: any XCUIElementSnapshot) {
            if !node.frame.isEmpty, !window.contains(node.frame) {
                outside.append("\(node.label.isEmpty ? node.identifier : node.label) at \(node.frame)")
            }
            node.children.forEach(walk)
        }
        walk(try card.snapshot())
        XCTAssertEqual(outside, [], "past the window's edges (\(window))")

        let composer = app.textViews.firstMatch.exists ? app.textViews.firstMatch : app.textFields.firstMatch
        XCTAssertTrue(composer.exists, "no composer")
        XCTAssertTrue(window.contains(composer.frame), "the composer is \(composer.frame), the window \(window)")
    }

    /// Launched with Research Buddy quiet: a turn an earlier test left running in its chat would make
    /// this one's message a redirect (Hermes's default busy mode), so it's stopped first.
    @MainActor
    private func launch(_ arguments: [String]) async throws -> XCUIApplication {
        let stopped = try await mock("stop-turns", ["profile": "researcher"])
        XCTAssertEqual(stopped, 200, "Research Buddy's turn didn't stop (restart the mock after pulling)")
        let bundle = Bundle(for: RequestCardUITests.self)
        func setting(_ key: String, _ fallback: String) -> String {
            (bundle.object(forInfoDictionaryKey: key) as? String).flatMap { $0.isEmpty ? nil : $0 } ?? fallback
        }
        let app = XCUIApplication()
        app.launchArguments = [
            "-HERMES_BOOTSTRAP_URL", setting("HermesMockGateway", "http://127.0.0.1:18642"),
            "-HERMES_BOOTSTRAP_KEY", "dev-key-0123456789abcdef",
            "-HERMES_BOOTSTRAP_BACKEND", setting("HermesMockBackend", "http://127.0.0.1:19119"),
            "-HERMES_TIPS", "hide", "-HERMES_WHATS_NEW", "NO",
            // One message, and no notifications ask over the chat.
            "-HERMES_SEND_HERE_ROUNDS", "1", "-push.primeDeclines", "2",
        ] + arguments
        app.launch()
        return app
    }

    /// Exactly one item for Research Buddy's two questions below the newest `message`, the turn
    /// this test sent, and its label passes `holding`. Earlier turns in the chat sit above
    /// that message, and a long chat leaves them out of the accessibility tree, so only the newest
    /// turn is counted.
    @MainActor
    private func expectOneItemInTheNewestTurn(_ app: XCUIApplication, message: String = "clarify pair", holding: @escaping (String) -> Bool,
                                              timeout: TimeInterval, _ when: String) throws {
        let one = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            let found = self.itemsInTheNewestTurn(app, message: message)
            return found.count == 1 && holding(found[0].label)
        }, object: nil)
        if XCTWaiter().wait(for: [one], timeout: timeout) != .completed {
            XCTFail("not one answered item in the newest turn \(when): \(itemsInTheNewestTurn(app, message: message).map(\.label))")
        }
    }

    /// The items for Research Buddy's two questions below the newest `message`, with their frames.
    @MainActor
    private func itemsInTheNewestTurn(_ app: XCUIApplication, message: String = "clarify pair") -> [(label: String, frame: CGRect)] {
        guard let tree = try? app.snapshot() else { return [] }
        var messages: [CGRect] = [], items: [(label: String, frame: CGRect)] = []
        func walk(_ node: any XCUIElementSnapshot) {
            if node.label == "You: \(message)" { messages.append(node.frame) }
            // The whole item, not its "… asked 2 questions" caption.
            if node.elementType == .other, node.label.hasPrefix("Research Buddy asked 2 questions.") {
                items.append((node.label, node.frame))
            }
            node.children.forEach(walk)
        }
        walk(tree)
        guard let newest = messages.max(by: { $0.minY < $1.minY }) else { return [] }
        return items.filter { $0.frame.minY >= newest.maxY }
    }

    /// A choice on the request card: answered questions earlier in the chat show the same words.
    @MainActor
    private func choice(_ app: XCUIApplication, _ prefix: String) -> XCUIElement {
        app.descendants(matching: .any)["requestCard"].buttons.matching(NSPredicate(format: "label BEGINSWITH %@", prefix)).firstMatch
    }

    @MainActor
    private func element(_ app: XCUIApplication, _ format: String) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: format)).firstMatch
    }
}
