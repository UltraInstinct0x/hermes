import Foundation
import HermesActivityKit
import HermesKit
import Observation
#if os(iOS)
import HermesBox
import HermesPush
#endif

extension LedgerSource {
    var setupStatus: SetupStatus {
        let source = profileID.map { "\(gatewayID) · \($0)" } ?? gatewayID
        let id = "needs-you.\(source)"
        let title = String(localized: "Needs You · \(source)")
        switch state {
        case .live:
            return SetupStatus(id: id, state: .ready, title: title)
        case .unsupported:
            return SetupStatus(id: id, state: .limited, title: title,
                               fallback: String(localized: "\(source): open chats still show their requests."),
                               steps: [SetupStep(String(localized: "Set up the box ledger to see earlier requests."))])
        case .notAuthorized:
            return SetupStatus(id: id, state: .notSetUp, title: title,
                               detail: String(localized: "\(source): not authorized."),
                               steps: [SetupStep(String(localized: "Sign in to the owning gateway with access to this profile."))])
        case .offline:
            return SetupStatus(id: id, state: .unknown, title: title, detail: String(localized: "\(source): offline."))
        case .error:
            return SetupStatus(id: id, state: .unknown, title: title, detail: String(localized: "\(source): couldn't check requests."))
        }
    }
}

@MainActor
@Observable
final class NeedsYouFeed {
    private(set) var snapshot: LedgerSnapshot?
    private(set) var earlier: [LedgerRow] = []
    private(set) var moreHistory = true
    private(set) var loadingHistory = false
    private(set) var answering: Set<LedgerRow.ID> = []
    private(set) var receipts: [LedgerRow.ID: String] = [:]
    private(set) var answerErrors: [LedgerRow.ID: String] = [:]
    private(set) var requestNames: [LedgerRow.ID: RequestNames] = [:]
    private(set) var lookupRetries: [LedgerRow.ID: Int] = [:]
    private(set) var nativeClarifications: [LedgerRow.ID: NativeClarification] = [:]
    /// What the last published read couldn't check, by source (`docs/neo-requests.md`, Needs You).
    private(set) var coverageGaps: [LedgerCoverageGap] = []
    /// A read is under way: Check Again shows it instead of doing nothing visible.
    private(set) var isChecking = false

    struct NativeClarification: Sendable, Equatable {
        let reference: RequestReference
        let question: HermesRequest.Question
    }

    struct NativeApproval: Sendable {
        let reference: RequestReference
        let prompt: LedgerRow.NativeApproval
    }

    struct RequestNames: Sendable {
        let installID: String?
        let bot: String?
        let chat: String?
        let approval: ApprovalRequest?
        var clarification: NativeClarification? = nil
        var nativeApproval: NativeApproval? = nil
    }

    private enum Route: Sendable {
        case direct(BotRoster)
        case box(BackendClient, String)
    }

    private struct Settlement {
        let entry: RequestHistory.Entry
        let names: RequestNames?
        var route: Route?
        let routeGateway: UUID
        let owner: RequestHistory.Owner
        let receipt: String
    }

    private enum Cursor {
        case box(String)
        case end
    }

    private static func ledgerBackend(for roster: BotRoster) -> BackendClient {
        #if os(iOS)
        NeoBox.shared.ledgerBackend(for: roster.backendClient)
        #else
        roster.backendClient
        #endif
    }

    @ObservationIgnored private var routes = LedgerRouteCache<Route>()
    @ObservationIgnored private var historyRoutes = LedgerRouteCache<Route>()
    @ObservationIgnored private var failedLookups: Set<LedgerRow.ID> = []
    @ObservationIgnored private var cursors: [UUID: Cursor] = [:]
    @ObservationIgnored private var boxBackends: [UUID: BackendClient] = [:]
    @ObservationIgnored private var boxLiveSources: [UUID: Set<LedgerSource.ID>] = [:]
    @ObservationIgnored private let ledgerRefresh = LedgerRefresh()
    private var settlements: [Settlement] = []
    #if os(iOS)
    @ObservationIgnored var watchRequestsDidChange: (() -> Void)?
    @ObservationIgnored private var watchRequestsRevision = 0
    #endif

    func refresh(_ workspaces: [BotWorkspace]) async {
        await ledgerRefresh.refresh { await refreshSnapshot(workspaces) }
    }

    private func refreshSnapshot(_ workspaces: [BotWorkspace]) async -> Bool {
        isChecking = true
        defer { isChecking = false }
        var routing = LedgerRouteCache<Route>()
        var boxes: [UUID: BackendClient] = [:]
        var liveBoxSources: [UUID: Set<LedgerSource.ID>] = [:]
        var incomplete: [LedgerSource.ID: LedgerCoverageGap.Reason] = [:]
        var snapshots: [LedgerSnapshot] = []
        for workspace in workspaces {
            guard let roster = workspace.roster, !Task.isCancelled else { continue }
            var coverage: [LedgerSource] = []
            do {
                if let (backend, received) = try await roster.backendClient.federatedLedger(preferring: Self.ledgerBackend(for: roster)) {
                    // A Bot the gateway doesn't serve can't have requests; the box reports it as
                    // refused, so ask the gateway the way the box did (docs/neo-requests.md, Needs You).
                    var box = received.removingSources(await Self.unservedSources(box: received, backend: backend))
                    boxes[workspace.id] = backend
                    liveBoxSources[workspace.id] = Set((box.sources ?? []).filter { $0.state == .live }.map(\.id))
                    for source in box.sources ?? [] where source.state == .unsupported || source.state == .live {
                        guard source.profileID != nil else { continue }
                        let route = Route.box(backend, source.gatewayID)
                        do {
                            let scan = try await Self.scanLegacyRequests(source.id, route: route)
                            box = box.reconciling(source: source.id, sessions: scan.sessions, pending: scan.rows)
                            if let failure = scan.failure {
                                incomplete[source.id] = .chats(failed: scan.failedSessions, state: failure)
                            }
                        } catch {
                            incomplete[source.id] = .chats(failed: 0, state: RequestLedgerClient.state(of: error))
                        }
                    }
                    snapshots.append(box)
                    for row in box.open + box.recent {
                        if let alias = row.gatewayID { routing.set(.box(backend, alias), for: row.id, gateway: workspace.id) }
                    }
                    continue
                }
            } catch {
                coverage = [LedgerSource(id: .init(gatewayID: workspace.id.uuidString, profileID: nil),
                                         state: RequestLedgerClient.state(of: error))]
                snapshots.append(LedgerSnapshot(open: [], recent: [], openCount: 0, sources: coverage))
            }
            let profiles = roster.profiles.map(\.name)
            var open: [LedgerRow] = []
            let route = Route.direct(roster)
            for profile in profiles.isEmpty ? ["default"] : profiles {
                let source = LedgerSource.ID(gatewayID: workspace.id.uuidString, profileID: profile)
                do {
                    let scan = try await Self.scanLegacyRequests(source, route: route)
                    for row in scan.rows where routing[row.id] == nil { routing.set(route, for: row.id, gateway: workspace.id) }
                    open += scan.rows
                    coverage.append(.init(id: source, state: scan.failure ?? .unsupported))
                    if let failure = scan.failure {
                        incomplete[source] = .chats(failed: scan.failedSessions, state: failure)
                    }
                } catch let error where ProfileServing.isUnserved(error) {
                    // Not served by this gateway: no requests can wait there.
                    continue
                } catch {
                    coverage.append(.init(id: source, state: RequestLedgerClient.state(of: error)))
                }
            }
            snapshots.append(.init(open: open, recent: [], openCount: open.count, sources: coverage))
            workspace.ledgerSources = coverage
        }
        guard !Task.isCancelled else { return false }
        let merged = removingSettled(from: LedgerSnapshot.merge(snapshots))
        let gaps = LedgerCoverage.gaps(sources: merged.sources ?? [], scans: incomplete)
        #if os(iOS)
        let watchRequestsChanged = snapshot?.open != merged.open || snapshot?.sources != merged.sources
            || coverageGaps != gaps
        #endif
        coverageGaps = gaps
        snapshot = merged
        for workspace in workspaces where boxes[workspace.id] != nil {
            workspace.ledgerSources = merged.sources ?? []
        }
        routes.replace(with: routing)
        let active = Set(merged.open.map(\.id))
        let named = active.union(merged.recent.map(\.id)).union(earlier.map(\.id))
        requestNames = requestNames.filter { named.contains($0.key) }
        answerErrors = answerErrors.filter { active.contains($0.key) }
        nativeClarifications = nativeClarifications.filter { active.contains($0.key) }
        lookupRetries = lookupRetries.filter { routing[$0.key] != nil }
        // Cached names also hold live prompt metadata. Recheck it on each published snapshot.
        for id in active {
            lookupRetries[id, default: 0] += 1
        }
        failedLookups.removeAll()
        for (workspaceID, backend) in boxes where boxBackends[workspaceID] !== backend
            || !(liveBoxSources[workspaceID] ?? []).isSubset(of: boxLiveSources[workspaceID] ?? []) {
            cursors.removeValue(forKey: workspaceID)
        }
        boxBackends = boxes
        boxLiveSources = liveBoxSources
        updateMoreHistory(workspaces)
        #if os(iOS)
        if watchRequestsChanged {
            watchRequestsRevision += 1
            watchRequestsDidChange?()
        }
        #endif
        return true
    }

    func forgetGateway(_ id: UUID, installID: String?) {
        let removed = Set(settlements.filter {
            $0.owner.matches(removedGateway: id, removedInstallID: installID)
        }.map(\.entry.id))
        settlements.removeAll { removed.contains($0.entry.id) }
        for index in settlements.indices where settlements[index].routeGateway == id {
            settlements[index].route = nil
        }
        for key in removed { receipts[key] = nil }
        routes.remove(gateway: id)
        historyRoutes.remove(gateway: id)
    }

    private func removingSettled(from snapshot: LedgerSnapshot) -> LedgerSnapshot {
        let open = snapshot.open.filter { row in !settlements.contains { $0.entry.row.representsSameRequest(as: row) } }
        return LedgerSnapshot(open: open, recent: snapshot.recent, openCount: open.count, sources: snapshot.sources)
    }

    private func settle(_ row: LedgerRow, receipt: String? = nil, names: RequestNames? = nil, route: Route? = nil,
                        routeGateway: UUID? = nil) {
        guard let gateway = routes.gateway(for: row.id) ?? routeGateway,
              let route = routes[row.id] ?? route else { return }
        let verifiedInstall = names?.installID ?? requestNames[row.id]?.installID
        let owner: RequestHistory.Owner = switch route {
        case .direct(let roster): .direct(roster.botID)
        case .box: .federated(installID: verifiedInstall)
        }
        if let index = settlements.firstIndex(where: { $0.entry.row.representsSameRequest(as: row) }) {
            if let receipt {
                let previous = settlements[index]
                settlements[index] = Settlement(entry: previous.entry, names: previous.names ?? names,
                                                route: route, routeGateway: gateway,
                                                owner: verifiedInstall == nil ? previous.owner : owner, receipt: receipt)
            }
        } else {
            settlements.append(Settlement(entry: .init(row: row, date: .now), names: requestNames[row.id] ?? names,
                                          route: route, routeGateway: gateway, owner: owner,
                                          receipt: receipt ?? receipts[row.id] ?? String(localized: "No longer pending")))
        }
        if let snapshot { self.snapshot = removingSettled(from: snapshot) }
        requestNames[row.id] = nil
        nativeClarifications[row.id] = nil
        answerErrors[row.id] = nil
        #if os(iOS)
        watchRequestsDidChange?()
        #endif
    }

    var hubHistory: [RequestHistory.Entry] {
        RequestHistory.entries(local: settlements.map(\.entry), recent: snapshot?.recent ?? [], earlier: earlier)
    }

    var hasUncheckedSources: Bool { !coverageGaps.isEmpty }

    /// The chat scan's gap for a source the box reported readable, for Setup's Request Sources.
    func scanGap(for source: LedgerSource.ID) -> LedgerCoverageGap? {
        coverageGaps.first { gap in
            guard gap.id == source, case .chats = gap.reason else { return false }
            return true
        }
    }

    func displayNames(for row: LedgerRow) -> RequestNames? {
        settlements.first { $0.entry.id == row.id }?.names ?? requestNames[row.id]
    }

    func historyReceipt(for row: LedgerRow) -> String? {
        settlements.first { $0.entry.id == row.id }?.receipt ?? receipts[row.id]
    }

    func settleRequest(_ requestID: String, sessionIDs: Set<String>, profile: String?, workspace: BotWorkspace,
                       receipt: String?) {
        guard let app = workspace.app else { return }
        let matches = (snapshot?.open ?? []).filter { row in
            row.requestID == requestID && row.sessionID.map(sessionIDs.contains) == true
                && (profile == nil || (row.profileID ?? row.profile) == profile)
        }
        var unresolved: [(LedgerRow, Route, UUID)] = []
        for row in matches {
            if localWorkspace(for: row, in: app) === workspace {
                settle(row, receipt: receipt)
            } else if displayNames(for: row)?.installID == nil,
                      case let route? = routes[row.id], case .box = route,
                      let gateway = routes.gateway(for: row.id) {
                unresolved.append((row, route, gateway))
            }
        }
        if !unresolved.isEmpty {
            Task { [weak self, weak workspace] in
                guard let self, let workspace, let roster = workspace.roster else { return }
                defer { app.invalidateLedger() }
                for (row, route, gateway) in unresolved {
                    let profile = row.profileID ?? row.profile
                    guard let installID = try? await Self.withRoute(route, perform: { request in
                        try await RequestLedgerClient(transport: request).chatOwnerInstallID(profile: profile)
                    }), let owner = Self.workspace(installID: installID, in: app), owner === workspace,
                          workspace.roster === roster, app.workspaces[gateway] != nil else { continue }
                    let chat = row.chatSessionID.flatMap { workspace.session(forKey: workspace.unreadKey(forStoredSession: $0)) }
                    settle(row, receipt: receipt, names: RequestNames(installID: installID, bot: roster.bot(named: profile)?.title,
                                                                     chat: chat?.title, approval: nil), route: route, routeGateway: gateway)
                }
            }
            return
        }
        app.invalidateLedger()
    }

    /// The box's refused Bot sources whose gateway says it doesn't serve them (`ProfileServing`),
    /// asked through the box's own route to each gateway. A source whose answer is anything else
    /// stays reported.
    private static func unservedSources(box: LedgerSnapshot, backend: BackendClient) async -> Set<LedgerSource.ID> {
        let refused = Dictionary(grouping: (box.sources ?? []).filter { $0.state == .notAuthorized && $0.profileID != nil },
                                 by: \.gatewayID)
        var unserved: Set<LedgerSource.ID> = []
        for (gateway, sources) in refused.sorted(by: { $0.key < $1.key }) {
            let profiles = sources.compactMap(\.profileID)
            guard let names = try? await withRoute(.box(backend, gateway), perform: { request in
                try await ProfileServing.unserved(profiles, request: request)
            }) else { continue }
            unserved.formUnion(names.map { LedgerSource.ID(gatewayID: gateway, profileID: $0) })
        }
        return unserved
    }

    private static func scanLegacyRequests(
        _ id: LedgerSource.ID, route: Route
    ) async throws -> RequestLedgerClient.SessionScan {
        try await Self.withRoute(route) { request in
            try await RequestLedgerClient.scanLegacyRequests(source: id, request: request)
        }
    }

    private static func withRoute<T: Sendable>(
        _ route: Route, perform: @Sendable (@escaping RequestLedgerClient.Transport) async throws -> T
    ) async throws -> T {
        try await withSocket(route, receivesServerRequests: false) { socket in
            try await perform { try await socket.request($0, $1, timeout: .seconds(10)) }
        }
    }

    private static func withSocket<T: Sendable>(
        _ route: Route, receivesServerRequests: Bool, perform: @Sendable (GatewaySocket) async throws -> T
    ) async throws -> T {
        let socket: GatewaySocket
        switch route {
        case .direct(let roster):
            socket = GatewaySocket(url: try await roster.backendClient.gatewaySocketURL())
        case .box(let backend, let alias):
            socket = try await backend.ledgerSocket(gatewayID: alias, identity: .hermesApp)
        }
        do {
            try await socket.connect(receivesServerRequests: receivesServerRequests)
            let result = try await perform(socket)
            await socket.close()
            return result
        } catch {
            await socket.close()
            throw error
        }
    }

    func inlineChoices(_ row: LedgerRow) -> [ApprovalChoice] {
        guard routes[row.id] != nil, row.sessionID?.isEmpty == false, receipts[row.id] == nil,
              row.expiresAt.map({ $0 > Date.now.timeIntervalSince1970 }) ?? true,
              let approval = requestNames[row.id]?.approval,
              requestNames[row.id]?.nativeApproval.map({ $0.prompt.canReviewInApp }) != false,
              approval.canReviewCommandInApp else { return [] }
        return approval.choices.filter { $0 == .deny || $0 == .once }
    }

    func answer(_ row: LedgerRow, choice: ApprovalChoice, workspaces: [BotWorkspace]) async {
        if let card = requestNames[row.id]?.nativeApproval {
            guard inlineChoices(row).contains(choice) else { return }
            if await answerNativeRequest(card.reference, selection: .approval(allow: choice == .once),
                                         shown: card.prompt.command ?? "", reviewedInFeed: true) != nil {
                await refresh(workspaces)
            }
            return
        }
        guard inlineChoices(row).contains(choice), let session = row.sessionID, let route = routes[row.id],
              let gateway = routes.gateway(for: row.id),
              let shown = requestNames[row.id]?.approval,
              answering.insert(row.id).inserted else { return }
        defer { answering.remove(row.id) }
        answerErrors[row.id] = nil
        do {
            let sent = try await Self.answerOnOwner(row, session: session, route: route) { snapshot in
                guard self.routes.gateway(for: row.id) == gateway,
                      let live = row.legacyApproval(in: snapshot),
                      live.canReviewCommandInApp,
                      live.smartDenied == shown.smartDenied,
                      live.command == shown.command, live.choices.contains(choice) else { return nil }
                return .object(["choice": .string(choice.rawValue)])
            }
            receipts[row.id] = sent ? String(localized: "Answer sent from this device") : String(localized: "No longer pending")
            settle(row)
            await refresh(workspaces)
        } catch {
            answerErrors[row.id] = String(localized: "Couldn't answer. Try again.")
        }
    }

    private static func answerOnOwner(
        _ row: LedgerRow, session: String, route: Route, result: @MainActor @Sendable (JSONValue) -> JSONValue?
    ) async throws -> Bool {
        try await Self.withSocket(route, receivesServerRequests: true) { socket in
            let snapshot = try await socket.request("session.resume", Self.resume(session, profile: row.profileID ?? row.profile),
                                                    timeout: .seconds(10))
            guard let answer = await result(snapshot) else { return false }
            guard await socket.respond(to: row.requestID, result: answer) else { throw URLError(.networkConnectionLost) }
            return true
        }
    }

    func lookupRequest(_ ref: RequestReference, workspaces: [BotWorkspace]) async -> LedgerSnapshot.Lookup {
        await ledgerRefresh.waitForNextSnapshot { await self.refreshSnapshot(workspaces) }
        guard !Task.isCancelled else { return .unavailable }
        return lookupRequest(ref)
    }

    private func lookupRequest(_ ref: RequestReference) -> LedgerSnapshot.Lookup {
        guard let separator = ref.botKey.range(of: "::") else { return .unavailable }
        return snapshot?.lookup(gatewayID: String(ref.botKey[..<separator.lowerBound]),
                                profileID: String(ref.botKey[separator.upperBound...]),
                                sessionID: ref.sessionId, requestID: ref.requestId) ?? .unavailable
    }

    func resolveRequest(botKey: String, requestId: String, sessionId: String? = nil,
                        workspaces: [BotWorkspace]) async -> LedgerRow? {
        await ledgerRefresh.waitForNextSnapshot { await self.refreshSnapshot(workspaces) }
        return requestRow(botKey: botKey, requestId: requestId, sessionId: sessionId, includeRecent: true)
    }

    private func requestRow(botKey: String, requestId: String, sessionId: String?, includeRecent: Bool = false) -> LedgerRow? {
        guard let snapshot else { return nil }
        let matches = (snapshot.open + (includeRecent ? snapshot.recent : [])).filter {
            $0.requestID == requestId && (sessionId == nil || $0.sessionID == sessionId)
                && "\($0.gatewayID ?? "")::\($0.profileID ?? $0.profile)" == botKey
        }
        return matches.count == 1 ? matches.first : nil
    }

    func answerNativeRequest(_ ref: RequestReference, selection: RequestSelection, shown: String,
                             acceptsTypedAnswer: Bool = false, choiceOnCard: ApprovalChoice? = nil,
                             reviewedInFeed: Bool = false) async -> RequestActivityAttributes.ContentState.Outcome? {
        let row: LedgerRow
        switch lookupRequest(ref) {
        case .pending(let pending): row = pending
        case .notPending: return .noLongerWaiting
        case .unavailable: return nil
        }
        guard let route = routes[row.id] else { return nil }
        guard receipts[row.id] == nil, answering.insert(row.id).inserted else { return nil }
        answerErrors[row.id] = nil
        defer { answering.remove(row.id) }
        if ref.isFrame {
            guard row.kind == "clarify", case .clarification(let answer, let questionId) = selection,
                  let questionId else { return .noLongerWaiting }
            do {
                let sent = try await Self.answerOnOwner(row, session: ref.sessionId, route: route) { snapshot in
                    row.frameClarificationChoice(in: snapshot, questionID: questionId, shown: shown, answer: answer,
                                                 acceptsTypedAnswer: acceptsTypedAnswer)
                }
                let outcome: RequestActivityAttributes.ContentState.Outcome = sent ? .answered : .noLongerWaiting
                receipts[row.id] = RequestActivityPresentation.finalLine(outcome, answeredBy: nil)
                settle(row)
                return outcome
            } catch {
                return nil
            }
        }
        guard let generation = ref.executionGeneration else { return .noLongerWaiting }
        let shownSmartDenied = requestNames[row.id]?.approval?.smartDenied
        let outcome: RequestActivityAttributes.ContentState.Outcome
        do {
            outcome = try await Self.withSocket(route, receivesServerRequests: false) { socket in
                let profile = row.profileID ?? row.profile
                let live = try await socket.request("session.resume", Self.resume(ref.sessionId, profile: profile), timeout: .seconds(10))
                guard let prompt = Self.nativePrompt(in: live, reference: ref, kind: row.kind) else { return .noLongerWaiting }
                var params: [String: JSONValue] = [
                    "session_id": .string(ref.sessionId), "execution_generation": .number(Double(generation)),
                    "prompt_id": .string(ref.requestId), "profile": .string(profile),
                ]
                let method: String
                let success: RequestActivityAttributes.ContentState.Outcome
                switch selection {
                case .approval(let allow):
                    let choice = choiceOnCard ?? (allow ? .once : .deny)
                    guard let approval = row.nativeApproval(in: live, generation: ref.executionGeneration),
                          (approval.command ?? "") == shown, approval.approval.choices.contains(choice) else { return .noLongerWaiting }
                    if reviewedInFeed {
                        guard approval.canReviewInApp,
                              approval.approval.smartDenied == shownSmartDenied else { return .noLongerWaiting }
                    } else if choiceOnCard == nil {
                        guard prompt["edit"] == nil, !shown.isEmpty,
                              InlineApproval.isOrdinary(smartDenied: approval.approval.smartDenied,
                                                        memorySave: approval.approval.isMemorySave,
                                                        paymentFill: approval.approval.isPaymentFill),
                              choice == .deny || approval.approval.command.map(InlineApproval.showsWholeCommand) == true
                        else { return .noLongerWaiting }
                    }
                    params["choice"] = .string(choice.rawValue)
                    method = "approval.respond"
                    success = switch choice {
                    case .once: .allowedOnce
                    case .session: .allowedForSession
                    case .always: .allowedAlways
                    case .deny: .denied
                    }
                case .clarification(let answer, _):
                    guard row.kind == "clarify", prompt["question"]?.stringValue == shown,
                          acceptsTypedAnswer || (!answer.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                            && prompt["multi_select"]?.boolValue == false
                            && prompt["choices"]?.arrayValue?.contains(.string(answer)) == true) else { return .noLongerWaiting }
                    params["answer"] = .string(answer)
                    method = "clarify.respond"
                    success = .answered
                }
                let receipt = try await socket.request(method, params, timeout: .seconds(10))
                guard receipt["prompt_id"]?.stringValue == ref.requestId else { throw URLError(.badServerResponse) }
                switch receipt["status"]?.stringValue {
                case "resolved": return success
                case "already_resolved": return .noLongerWaiting
                default: throw URLError(.badServerResponse)
                }
            }
        } catch let error as GatewayRPCError where ["stale_generation", "approval_not_pending", "invalid_params"].contains(
            error.data?["reason"]?.stringValue ?? error.message) {
            outcome = .noLongerWaiting
        } catch {
            return nil
        }
        receipts[row.id] = RequestActivityPresentation.finalLine(outcome, answeredBy: nil)
        settle(row)
        return outcome
    }

    private nonisolated static func nativePrompt(in snapshot: JSONValue, reference: RequestReference, kind: String) -> JSONValue? {
        LedgerRow.nativePrompt(in: snapshot, sessionID: reference.sessionId, requestID: reference.requestId,
                               generation: reference.executionGeneration, kind: kind)
    }

    private nonisolated static func nativeApproval(_ row: LedgerRow, in snapshot: JSONValue) -> NativeApproval? {
        guard let approval = row.nativeApproval(in: snapshot), let gateway = row.gatewayID,
              let reference = RequestReference(botKey: "\(gateway)::\(row.profileID ?? row.profile)", requestId: row.requestID,
                                               sessionId: row.sessionID, executionGeneration: approval.generation) else { return nil }
        return NativeApproval(reference: reference, prompt: approval)
    }

    private nonisolated static func frameClarification(_ row: LedgerRow, in snapshot: JSONValue) -> NativeClarification? {
        guard let frame = row.openRequest(in: snapshot), let request = HermesRequest.parse(frame),
           case .clarify(let questions) = request.kind, questions.count == 1, let question = questions.first,
           frame.params["answers"]?[question.id] == nil, let gateway = row.gatewayID,
           let ref = RequestReference(botKey: "\(gateway)::\(row.profileID ?? row.profile)", requestId: row.requestID,
                                      sessionId: row.sessionID, executionGeneration: nil) else { return nil }
        return NativeClarification(reference: ref, question: question)
    }

    private nonisolated static func nativeClarification(_ row: LedgerRow, in snapshot: JSONValue) -> NativeClarification? {
        guard let gateway = row.gatewayID,
              let ref = RequestReference(botKey: "\(gateway)::\(row.profileID ?? row.profile)", requestId: row.requestID,
                                         sessionId: row.sessionID, executionGeneration: snapshot["execution_generation"]?.truncatedIntValue),
              let prompt = nativePrompt(in: snapshot, reference: ref, kind: "clarify"),
              let text = prompt["question"]?.stringValue, !text.isEmpty,
              let multiSelect = prompt["multi_select"]?.boolValue,
              let rawChoices = prompt["choices"]?.arrayValue else { return nil }
        let choices = rawChoices.compactMap(\.stringValue)
        guard rawChoices.count == choices.count, Set(choices).count == choices.count else { return nil }
        return NativeClarification(reference: ref, question: .init(id: ref.requestId, question: text, choices: choices, multiSelect: multiSelect))
    }

    func inlineClarificationChoices(_ row: LedgerRow) -> [String] {
        guard receipts[row.id] == nil, row.expiresAt.map({ $0 > Date.now.timeIntervalSince1970 }) ?? true,
              let q = nativeClarifications[row.id]?.question, !q.multiSelect else { return [] }
        return q.choices
    }

    func answerClarification(_ row: LedgerRow, choice: String, workspaces: [BotWorkspace]) async {
        guard inlineClarificationChoices(row).contains(choice), let card = nativeClarifications[row.id] else { return }
        let outcome = await answerNativeRequest(card.reference,
                                               selection: .clarification(choice, questionId: card.reference.isFrame ? card.question.id : nil),
                                               shown: card.question.question)
        if let outcome {
            receipts[row.id] = RequestActivityPresentation.finalLine(outcome, answeredBy: nil)
            await refresh(workspaces)
        } else {
            answerErrors[row.id] = String(localized: "Couldn't answer. Try again.")
        }
    }

    /// Prototype: a typed answer to a waiting clarify, sent from the Needs You Composer as the
    /// chat's Composer would send it (`acceptsTypedAnswer`). True once it went.
    @discardableResult
    func answerClarification(_ row: LedgerRow, text: String, workspaces: [BotWorkspace]) async -> Bool {
        guard let card = nativeClarifications[row.id] else { return false }
        let outcome = await answerNativeRequest(card.reference,
                                               selection: .clarification(text, questionId: card.reference.isFrame ? card.question.id : nil),
                                               shown: card.question.question, acceptsTypedAnswer: true)
        if let outcome {
            receipts[row.id] = RequestActivityPresentation.finalLine(outcome, answeredBy: nil)
            await refresh(workspaces)
            return true
        }
        answerErrors[row.id] = String(localized: "Couldn't answer. Try again.")
        return false
    }

    /// Bots keeps the selected gateway's visible profiles; Chats remains the federated view.
    func pendingRows(in workspace: BotWorkspace, app: AppModel, matching query: String) -> [LedgerRow] {
        let profiles = Set((workspace.roster?.visibleBots ?? []).filter { $0.matchesInboxQuery(query) }.map(\.name))
        return (snapshot?.open ?? []).filter {
            profiles.contains($0.profileID ?? $0.profile) && localWorkspace(for: $0, in: app) === workspace
        }
    }

    func openClarification(_ row: LedgerRow, reference: RequestReference? = nil, in conversation: ConversationModel) async {
        if let route = routes[row.id], let session = row.sessionID, row.state == "open" {
            let profile = row.profileID ?? row.profile
            let live = try? await Self.withRoute(route) {
                try await $0("session.resume", Self.resume(session, profile: profile))
            }
            if let live, let card = Self.nativeClarification(row, in: live), reference == nil || reference == card.reference {
                conversation.ledgerClarification = card
                return
            }
            if reference == nil || reference?.isFrame == true,
               let live, let frame = row.openRequest(in: live), let request = HermesRequest.parse(frame) {
                conversation.receive(request)
                conversation.shownWaitingID = "r:" + request.id
                return
            }
        }
        conversation.recordRequestOutcome(.noLongerWaiting)
    }

    func openApproval(_ row: LedgerRow, reference: RequestReference? = nil, in conversation: ConversationModel) async {
        if let route = routes[row.id], let session = row.sessionID, row.state == "open" {
            let live = try? await Self.withRoute(route) {
                try await $0("session.resume", Self.resume(session, profile: row.profileID ?? row.profile))
            }
            if let live, let card = Self.nativeApproval(row, in: live), reference == nil || reference == card.reference {
                conversation.ledgerApproval = card
                return
            }
            if reference == nil, let live, row.legacyApproval(in: live) != nil { return }
        }
        conversation.recordRequestOutcome(.noLongerWaiting)
    }

    #if os(iOS)
    func watchRequests(_ workspaces: [BotWorkspace], usePublished: Bool) async -> WatchCompanion.Response {
        if !usePublished || snapshot == nil {
            await ledgerRefresh.waitForNextSnapshot { await self.refreshSnapshot(workspaces) }
        }
        while !Task.isCancelled, let snapshot {
            let revision = watchRequestsRevision
            let result = await watchCards(snapshot, workspaces: workspaces)
            if revision == watchRequestsRevision { return result }
        }
        return .unavailable
    }

    private func watchCards(_ snapshot: LedgerSnapshot, workspaces: [BotWorkspace]) async -> WatchCompanion.Response {
        var cards: [WatchCompanion.RequestCard] = []
        var incomplete = hasUncheckedSources || workspaces.contains { $0.roster == nil }
        for row in snapshot.open where row.kind == "approval" || row.kind == "clarify" {
            guard !Task.isCancelled else { return .unavailable }
            guard let session = row.sessionID, !session.isEmpty, let route = routes[row.id],
                  let gateway = routes.gateway(for: row.id) else {
                incomplete = true
                continue
            }
            let profile = row.profileID ?? row.profile
            let bot: String
            switch route {
            case .direct(let roster):
                bot = roster.bot(named: profile)?.title ?? profile
            case .box:
                bot = profile
            }
            do {
                let card = try await Self.withRoute(route) { request in
                    let live = try await request("session.resume", Self.resume(session, profile: profile))
                    let title = live["info"]?["title"]?.stringValue
                    let source = [bot, title].compactMap { $0 }.filter { !$0.isEmpty }
                    return WatchCompanion.RequestCard(row: row, snapshot: live, gateway: gateway,
                                                      source: (source.first == source.last ? Array(source.prefix(1)) : source)
                                                        .joined(separator: " · "))
                }
                if let card { cards.append(card) }
            } catch {
                incomplete = true
            }
        }
        return .openRequests(cards.filter { card in
            guard let id = card.id.row else { return false }
            return routes.gateway(for: id) == card.id.gateway
        }, incomplete: incomplete)
    }

    func answerFromWatch(_ card: WatchCompanion.RequestCard, answer: WatchCompanion.RequestAnswer) async -> WatchCompanion.AnswerStatus {
        guard !card.isExpired() else { return .noLongerPending }
        guard card.result(for: answer) != nil else { return .invalidAnswer }
        guard let id = card.id.row, let gateway = card.id.gateway, routes.gateway(for: id) == gateway,
              let row = snapshot?.open.first(where: { WatchCompanion.RequestCard.identity(of: $0, gateway: gateway) == card.id }),
              let session = row.sessionID, let route = routes[id] else { return .noLongerPending }
        guard answering.insert(row.id).inserted else { return .unavailable }
        defer { answering.remove(row.id) }
        do {
            let sent = try await Self.answerOnOwner(row, session: session, route: route) { snapshot in
                guard self.routes.gateway(for: id) == gateway,
                      let live = WatchCompanion.RequestCard(row: row, snapshot: snapshot, gateway: gateway, source: card.source),
                      live.content == card.content else { return nil }
                return live.result(for: answer)
            }
            return sent ? .sent : .noLongerPending
        } catch {
            return routes.gateway(for: id) == gateway ? .unavailable : .noLongerPending
        }
    }
    #endif

    static func answeredBy(_ winner: LedgerAnswerer?) -> String {
        let name = winner?.label ?? String(localized: "Unknown device")
        return String(localized: "Answered by \(name)")
    }

    @discardableResult
    func openLocalChat(_ row: LedgerRow, app: AppModel, window: UUID?) -> ConversationModel? {
        guard let workspace = localWorkspace(for: row, in: app), let session = row.chatSessionID else { return nil }
        return openChat(session, profile: row.profileID ?? row.profile, title: displayNames(for: row)?.chat,
                        in: workspace, app: app, window: window)
    }

    #if os(iOS)
    func openStoredChat(_ session: String, gateway: String, profile: String, boxHost: String, app: AppModel, window: UUID?) async -> Bool {
        let backends = app.workspaces.values.compactMap(\.roster).map(Self.ledgerBackend).filter { $0.baseURL.host() == boxHost }
        var installs: Set<String> = []
        for backend in backends {
            let install = try? await Self.withRoute(.box(backend, gateway)) { request in
                try await RequestLedgerClient(transport: request).chatOwnerInstallID(profile: profile)
            }
            if let install { installs.insert(install) }
        }
        guard !Task.isCancelled, installs.count == 1, let install = installs.first else { return false }
        let rosters = app.workspaces.compactMapValues(\.roster)
        let clients = rosters.mapValues(\.backendClient)
        let identities = rosters.map { (id: $0.key, installID: $0.value.installID) }
        let owner = await LedgerChatOwner.resolve(installID: install, workspaces: identities) { id in
            guard let client = clients[id] else { return nil }
            return try? await AppModel.withDeadline(seconds: 3) { try await client.status().installID }
        }
        guard let owner, let workspace = app.workspaces[owner], let roster = workspace.roster,
              roster.backendClient === clients[owner],
              roster.installID == nil || roster.installID == install else { return false }
        return openChat(session, profile: profile, title: nil, in: workspace, app: app, window: window) != nil
    }
    #endif

    private func openChat(_ session: String, profile: String, title: String?, in workspace: BotWorkspace,
                          app: AppModel, window: UUID?) -> ConversationModel? {
        app.select(workspace.id, in: window)
        if let conversation = workspace.openCanonicalBotChat(session, profile: profile) {
            return conversation
        } else {
            workspace.sidebarMode = .chats
            let key = workspace.unreadKey(forStoredSession: session)
            var chat = workspace.session(forKey: key) ?? HermesSession.opened(id: session)
            if !chat.hasRealTitle { chat.title = title }
            workspace.openLedgerChat(chat, profile: profile)
            return workspace.conversation(forKey: chat.stableID)
        }
    }

    func localWorkspace(for row: LedgerRow, in app: AppModel) -> BotWorkspace? {
        guard row.sessionID != nil else { return nil }
        switch displayRoute(for: row) {
        case .direct(let roster):
            return app.workspaces.values.first { $0.roster === roster }
        case .box:
            guard let installID = displayNames(for: row)?.installID else { return nil }
            return Self.workspace(installID: installID, in: app)
        case nil:
            guard let settlement = settlements.first(where: { $0.entry.id == row.id }),
                  case .federated(let installID?) = settlement.owner else { return nil }
            return Self.workspace(installID: installID, in: app)
        }
    }

    private static func workspace(installID: String, in app: AppModel) -> BotWorkspace? {
        let matches = app.workspaces.values.filter { $0.roster?.installID == installID }
        return matches.count == 1 ? matches.first : nil
    }

    private func displayRoute(for row: LedgerRow) -> Route? {
        if let route = routes[row.id] { return route }
        if let route = settlements.first(where: { $0.entry.id == row.id })?.route { return route }
        guard let gateway = historyRoutes.gateway(for: row.id),
              case .box(let backend, _) = historyRoutes[row.id], boxBackends[gateway] === backend else { return nil }
        return historyRoutes[row.id]
    }

    func loadRequestNames(_ row: LedgerRow) async {
        guard !Task.isCancelled, let route = displayRoute(for: row) else { return }
        let profile = row.profileID ?? row.profile
        do {
            let names: RequestNames? = try await Self.withRoute(route) { request in
                let profiles = try await request("profiles.list", ["include_sessions": .bool(false)])
                let installID = profiles["install_id"]?.stringValue.flatMap { $0.isEmpty ? nil : $0 }
                let bot = profiles["profiles"]?.arrayValue?.first { $0["name"]?.stringValue == profile }.map(BotProfile.init(json:))
                guard let id = row.sessionID, let chatID = row.chatSessionID else {
                    return RequestNames(installID: installID, bot: bot?.title, chat: nil, approval: nil)
                }
                let list = try await request("session.list", [
                    "profile": .string(profile), "limit": .number(200), "include_hidden": .bool(true),
                ])
                let chat = list["sessions"]?.arrayValue?.first {
                    $0["id"]?.stringValue == chatID || $0["resolved_id"]?.stringValue == chatID
                }
                var approval: ApprovalRequest?
                var clarification: NativeClarification?
                var nativeApproval: NativeApproval?
                if row.state == "open", row.kind == "approval" || row.kind == "clarify" {
                    let snapshot = try await request("session.resume", Self.resume(id, profile: profile))
                    if row.isPending(in: snapshot) == false { return nil as RequestNames? }
                    nativeApproval = Self.nativeApproval(row, in: snapshot)
                    approval = nativeApproval?.prompt.approval ?? row.legacyApproval(in: snapshot)
                    if row.kind == "clarify" {
                        clarification = Self.nativeClarification(row, in: snapshot) ?? Self.frameClarification(row, in: snapshot)
                    }
                }
                return Optional(RequestNames(installID: installID, bot: bot?.title, chat: chat?["title"]?.stringValue,
                                    approval: approval, clarification: clarification, nativeApproval: nativeApproval))
            }
            guard !Task.isCancelled else { return }
            // Settled notification links still need the owner identity to open their chat.
            guard let snapshot, (snapshot.open + snapshot.recent + earlier).contains(where: { $0.id == row.id }) else { return }
            guard let names else { settle(row); return }
            requestNames[row.id] = names
            if snapshot.open.contains(where: { $0.id == row.id }) {
                nativeClarifications[row.id] = names.clarification
            }
            failedLookups.remove(row.id)
        } catch {
            if !Task.isCancelled, requestNames[row.id] == nil { failedLookups.insert(row.id) }
        }
    }

    private static func resume(_ session: String, profile: String) -> [String: JSONValue] {
        ["session_id": .string(session), "profile": .string(profile), "omit_messages": .bool(true)]
    }

    func represents(_ session: HermesSession, in workspace: BotWorkspace, app: AppModel) -> Bool {
        snapshot?.open.contains { row in
            (row.chatSessionID == session.id || row.chatSessionID == session.stableID)
                && localWorkspace(for: row, in: app) === workspace
        } == true
    }

    func loadEarlier(_ workspaces: [BotWorkspace]) async {
        guard !loadingHistory, moreHistory else { return }
        loadingHistory = true
        defer { loadingHistory = false }
        var rows: [LedgerRow] = []
        for workspace in workspaces {
            let key = workspace.id
            guard workspace.roster != nil, let backend = boxBackends[key] else { continue }
            if case .end? = cursors[key] { continue }
            let before: String?
            if case .box(let cursor)? = cursors[key] { before = cursor } else { before = nil }
            if let page = try? await backend.federatedLedgerHistory(before: before), boxBackends[key] === backend {
                for row in page.requests where row.state != "open" {
                    rows.append(row)
                    if let alias = row.gatewayID { historyRoutes.set(.box(backend, alias), for: row.id, gateway: key) }
                }
                cursors[key] = page.nextBefore.map(Cursor.box) ?? .end
            }
        }
        var seen: Set<LedgerRow.ID> = []
        earlier = (earlier + rows).sorted { $0.createdAt > $1.createdAt }.filter { seen.insert($0.id).inserted }
        updateMoreHistory(workspaces)
    }

    private func updateMoreHistory(_ workspaces: [BotWorkspace]) {
        moreHistory = workspaces.contains { workspace in
            if case .end? = cursors[workspace.id] { return false }
            return boxLiveSources[workspace.id]?.isEmpty == false
        }
    }
}
