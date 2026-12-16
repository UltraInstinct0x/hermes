import Foundation
import HermesKit
import HermesPush
import Observation
import os

/// Board cards waiting for a person, in Needs You and on the Watch (`docs/neo-requests.md`,
/// Board questions). The cards are the store: every connected gateway's boards are read again
/// with the request ledger, and nothing about them is kept on the device. Card titles, questions
/// and answers are never logged.
@MainActor
@Observable
final class NeedsYouBoardFeed {
    /// An answer sent from this device in this run, kept under Earlier with what was sent.
    struct Receipt: Identifiable, Sendable {
        let request: BoardRequest
        let answer: String?
        let line: String
        let date: Date
        var id: BoardRequest.QuestionID { request.questionID }
    }

    /// Cards waiting for an answer, newest question first.
    private(set) var requests: [BoardRequest] = []
    /// Stopped and Triage cards: nobody asked anything, but nothing moves them on until a person
    /// does. Newest first.
    private(set) var followUps: [BoardFollowUp] = []
    private(set) var receipts: [Receipt] = []
    private(set) var sending: Set<BoardRequest.ID> = []
    private(set) var errors: [BoardRequest.ID: String] = [:]
    /// Gateways whose Board couldn't be read on the last check, by name.
    private(set) var unreadGateways: [String] = []
    private(set) var hasLoaded = false
    private(set) var isChecking = false

    #if os(iOS)
    @ObservationIgnored var requestsDidChange: (() -> Void)?
    #endif
    @ObservationIgnored private var reading: Task<Void, Never>?
    @ObservationIgnored private var needsRefresh = false
    @ObservationIgnored private var latestWorkspaces: [BotWorkspace] = []
    private nonisolated static let log = Logger(subsystem: "co.caffeinatedcode.hermes", category: "needs-you-board")

    /// Reads every connected gateway's Boards again. A call during a read waits for one more
    /// read, so its caller sees cards at least as new as its call.
    func refresh(_ workspaces: [BotWorkspace]) async {
        latestWorkspaces = workspaces
        if let reading {
            needsRefresh = true
            await reading.value
            return
        }
        isChecking = true
        let task = Task { [weak self] in
            guard let self else { return }
            defer { isChecking = false }
            repeat {
                needsRefresh = false
                await read(latestWorkspaces)
            } while needsRefresh
        }
        reading = task
        await task.value
        if reading == task { reading = nil }
    }

    #if os(iOS)
    /// How long the Watch waits for the Boards. It polls for 45 seconds (`WatchLink.checkRequests`),
    /// so a Board that stalls must not hold back the chat requests already checked: past this the
    /// list keeps the cards from the last read and is marked incomplete, and the read finishes
    /// for the hub.
    static let watchReadBudget: Duration = .seconds(15)

    /// The Watch's rows: every waiting card, after a fresh read, and whether a Board couldn't be read
    /// (or didn't answer in time).
    func watchCards(_ workspaces: [BotWorkspace]) async -> (cards: [WatchCompanion.RequestCard], incomplete: Bool) {
        let read = Task { await refresh(workspaces) }
        let finished = await Self.finishes(read, within: Self.watchReadBudget)
        let cards = requests.map { request in
            WatchCompanion.RequestCard(board: request, source: [asker(of: request), request.card.title]
                .map(VisibleText.of).joined(separator: " · "))
        }
        return (cards, !finished || !unreadGateways.isEmpty)
    }

    /// Whether `task` finishes within `budget`; it keeps running either way.
    static func finishes(_ task: Task<Void, Never>, within budget: Duration) async -> Bool {
        let race = Race()
        return await withCheckedContinuation { continuation in
            race.continuation = continuation
            Task { @MainActor in
                await task.value
                race.finish(true)
            }
            Task { @MainActor in
                try? await Task.sleep(for: budget)
                race.finish(false)
            }
        }
    }

    /// Resumes the race once, with whichever side finished first.
    private final class Race {
        var continuation: CheckedContinuation<Bool, Never>?

        func finish(_ finished: Bool) {
            continuation?.resume(returning: finished)
            continuation = nil
        }
    }

    /// Answers from the Watch go through the same checks as the hub's Reply and Continue.
    func answerFromWatch(_ card: WatchCompanion.RequestCard, answer: WatchCompanion.RequestAnswer,
                         workspaces: [BotWorkspace]) async -> WatchCompanion.AnswerStatus {
        guard let id = card.id.card else { return .noLongerPending }
        guard let text = card.boardAnswer(for: answer) else { return .invalidAnswer }
        guard let request = requests.first(where: { $0.id == id }),
              WatchCompanion.RequestCard(board: request, source: card.source).id == card.id else { return .noLongerPending }
        guard await self.answer(request, text: text, workspaces: workspaces) else { return .unavailable }
        return receipts.first { $0.id == request.questionID }?.answer == nil ? .noLongerPending : .sent
    }

    private func asker(of request: BoardRequest) -> String {
        guard let profile = request.card.assignee else { return String(localized: "Hermes") }
        return latestWorkspaces.first { $0.id == request.id.gateway }?.roster?.bot(named: profile)?.title ?? profile
    }
    #endif

    private func read(_ workspaces: [BotWorkspace]) async {
        var found: [BoardRequest] = []
        var foundFollowUps: [BoardFollowUp] = []
        var unread: [String] = []
        var seenInstalls: Set<String> = []
        for workspace in workspaces {
            guard let roster = workspace.roster, roster.isConnected else { continue }
            // Two gateways in the app can be the same Hermes: its boards count once.
            if let install = roster.installID, !seenInstalls.insert(install).inserted { continue }
            switch await Self.waiting(on: roster.boardClient, gateway: workspace.id) {
            case .read(let requests, let followUps, let complete):
                found += requests
                foundFollowUps += followUps
                if !complete { unread.append(workspace.bot.name) }
            case .noBoard: break
            case .failed: unread.append(workspace.bot.name)
            case .cancelled: return
            }
            guard !Task.isCancelled else { return }
        }
        guard !Task.isCancelled else { return }
        // A card this device just answered can still read as blocked on a slow board.
        let previous = requests
        requests = found.filter { request in
            !receipts.contains { $0.id == request.questionID }
        }
        .sorted { ($0.askedAt ?? .distantPast) > ($1.askedAt ?? .distantPast) }
        followUps = foundFollowUps.sorted { ($0.since ?? .distantPast) > ($1.since ?? .distantPast) }
        errors = errors.filter { id, _ in requests.contains { $0.id == id } || followUps.contains { $0.id == id } }
        unreadGateways = unread
        hasLoaded = true
        #if os(iOS)
        if previous != requests { requestsDidChange?() }
        #endif
    }

    /// Sends a typed answer: the card is read again first, and the answer goes only while it still
    /// waits on the same question. The answer becomes a comment, then the card moves to Ready, which
    /// unblocks it (`docs/board.md` §1, Answer a blocked card). A retry after the comment went
    /// through doesn't post it twice. True when the card no longer waits here.
    @discardableResult
    func answer(_ request: BoardRequest, text: String, workspaces: [BotWorkspace]) async -> Bool {
        let answer = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !answer.isEmpty, sending.insert(request.id).inserted else { return false }
        defer { sending.remove(request.id) }
        errors[request.id] = nil
        guard let roster = workspaces.first(where: { $0.id == request.id.gateway })?.roster, roster.isConnected else {
            errors[request.id] = String(localized: "Couldn't reach this card's gateway. Try again.")
            return false
        }
        let client = roster.boardClient
        let board = request.id.board, card = request.id.card
        do {
            let detail = try await client.boardCard(card, board: board)
            guard request.isStillAsked(by: detail) else {
                settle(request, answer: nil, line: String(localized: "No longer waiting"))
                return true
            }
            if !request.hasComment(answer, in: detail) {
                try await client.commentOnBoardCard(card, board: board, body: answer)
            }
            let moved = try await client.updateBoardCard(card, board: board, column: "ready")
            settle(request, answer: answer, line: Self.landing(moved?.column))
            return true
        } catch BackendClient.Failure.http(404, _) {
            settle(request, answer: nil, line: String(localized: "No longer waiting"))
            return true
        } catch {
            errors[request.id] = Self.refusal(error) ?? String(localized: "Couldn't send the answer. Try again.")
            return false
        }
    }

    /// Moves a stopped card back to Ready (Retry) or to Done, as the Board's own buttons do. The
    /// card is read again first and moves only while it still waits the same way, so a card someone
    /// already moved on isn't queued again. A refusal shows on the card; a card that's gone or moved
    /// on leaves the list.
    func move(_ followUp: BoardFollowUp, to column: String, workspaces: [BotWorkspace]) async {
        guard sending.insert(followUp.id).inserted else { return }
        defer { sending.remove(followUp.id) }
        errors[followUp.id] = nil
        guard let roster = workspaces.first(where: { $0.id == followUp.id.gateway })?.roster, roster.isConnected else {
            errors[followUp.id] = String(localized: "Couldn't reach this card's gateway. Try again.")
            return
        }
        let client = roster.boardClient
        do {
            let detail = try await client.boardCard(followUp.id.card, board: followUp.id.board)
            guard BoardFollowUp.kind(of: detail.card) == followUp.kind else {
                followUps.removeAll { $0.id == followUp.id }
                return
            }
            if column == "done" {
                // Approving a review needs no note of ours: Hermes records the review's own.
                let summary = followUp.kind == .review ? nil : BackendClient.markedDoneSummary
                try await client.finishBoardCard(followUp.id.card, board: followUp.id.board, summary: summary)
            } else {
                try await client.updateBoardCard(followUp.id.card, board: followUp.id.board, column: column)
            }
            followUps.removeAll { $0.id == followUp.id }
        } catch BackendClient.Failure.http(404, _) {
            followUps.removeAll { $0.id == followUp.id }
        } catch {
            errors[followUp.id] = Self.refusal(error) ?? String(localized: "Couldn't move the card. Try again.")
        }
    }

    private func settle(_ request: BoardRequest, answer: String?, line: String) {
        requests.removeAll { $0.id == request.id }
        // Only this question's receipt is replaced: an earlier question on the same card keeps its own.
        receipts.removeAll { $0.id == request.questionID }
        receipts.insert(Receipt(request: request, answer: answer, line: line, date: .now), at: 0)
        errors[request.id] = nil
        #if os(iOS)
        requestsDidChange?()
        #endif
    }

    /// Where the card went: an unblock lands back in the phase it left, or To Do while it still
    /// waits on other cards (`unblock_task`).
    private static func landing(_ column: String?) -> String {
        switch column {
        case "ready": String(localized: "Answer sent. The card is back in Ready.")
        case "todo": String(localized: "Answer sent. The card waits for other cards first.")
        case "review": String(localized: "Answer sent. The card is back in Review.")
        default: String(localized: "Answer sent")
        }
    }

    private static func refusal(_ error: any Error) -> String? {
        guard case BackendClient.Failure.http(let status, let detail?) = error, [400, 409].contains(status), !detail.isEmpty else { return nil }
        return BoardCopy.refusal(detail)
    }

    private enum Read: Sendable {
        case read([BoardRequest], [BoardFollowUp], complete: Bool)
        case noBoard
        case failed
        case cancelled
    }

    /// Every board's waiting, stopped and Triage cards on one gateway. One board that can't be read marks the gateway
    /// unread but keeps the cards the others gave.
    private nonisolated static func waiting(on client: BackendClient, gateway: UUID) async -> Read {
        let boards: [BoardInfo]
        do {
            boards = try await client.boards()
        } catch BackendClient.Failure.http(404, _) {
            // No kanban plugin, or it's turned off: nothing to check (Setup shows the Board's state).
            return .noBoard
        } catch is CancellationError {
            return .cancelled
        } catch {
            log.notice("board read: \((error as NSError).domain, privacy: .public) \((error as NSError).code, privacy: .public)")
            return .failed
        }
        var requests: [BoardRequest] = []
        var followUps: [BoardFollowUp] = []
        var failed = false
        // Without the workflow the cards still show; they only lose Retry and Mark Done.
        let workflow = try? await client.boardWorkflow()
        for board in boards {
            let snapshot: BoardSnapshot
            do {
                snapshot = try await client.board(board.slug)
            } catch is CancellationError {
                return .cancelled
            } catch {
                log.notice("board read: \((error as NSError).domain, privacy: .public) \((error as NSError).code, privacy: .public)")
                failed = true
                continue
            }
            followUps += BoardFollowUp.all(gateway: gateway, board: board, snapshot: snapshot, workflow: workflow)
            for card in snapshot.cards where BoardRequest.isWaiting(card) {
                do {
                    let detail = try await client.boardCard(card.id, board: board.slug)
                    if let request = BoardRequest(gateway: gateway, board: board, detail: detail) { requests.append(request) }
                } catch BackendClient.Failure.http(404, _) {
                    continue
                } catch is CancellationError {
                    return .cancelled
                } catch {
                    log.notice("board card read: \((error as NSError).domain, privacy: .public) \((error as NSError).code, privacy: .public)")
                    failed = true
                }
            }
        }
        return failed && requests.isEmpty && followUps.isEmpty ? .failed : .read(requests, followUps, complete: !failed)
    }
}
