import Foundation
import HermesKit
import HermesPush
import Observation
import os

/// Widget questions waiting for the person, in Needs You (`docs/neo-requests.md`, Widget questions).
/// The gateway's widget store is the store: `/app-widgets open` is read again with the request
/// ledger on every connected gateway, and nothing about the widgets is kept on the device. An
/// answer goes as the widget's own answer message in its chat, where the Bot claims it before it
/// acts (`docs/widgets.md` §5, §6). Titles, questions and answers are never logged.
@MainActor
@Observable
final class NeedsYouWidgetFeed {
    /// An answered or resolved question under Earlier: sent from this device in this run (with the
    /// answer), or settled anywhere in the last day as the gateway reports it.
    struct Receipt: Identifiable, Sendable {
        let request: WidgetRequest
        let answer: String?
        let line: String
        let date: Date
        var id: WidgetRequest.ID { request.id }
    }

    /// Questions waiting for an answer, newest first.
    private(set) var requests: [WidgetRequest] = []
    private(set) var sending: Set<WidgetRequest.ID> = []
    private(set) var errors: [WidgetRequest.ID: String] = [:]
    /// Gateways whose questions couldn't be read on the last check, with why.
    private(set) var unreadGateways: [(name: String, outdated: Bool)] = []
    private(set) var hasLoaded = false
    private(set) var isChecking = false
    /// Answers sent from this device in this run.
    private var sent: [Receipt] = []
    /// What the gateways report settled in the last day.
    private var settled: [WidgetRequest] = []

    /// Called when the waiting questions change: the Watch is told to read them again, and the app
    /// badge follows (`docs/neo-requests.md`, Widget questions).
    @ObservationIgnored var requestsDidChange: (() -> Void)?
    @ObservationIgnored private var reading: Task<Void, Never>?
    @ObservationIgnored private var needsRefresh = false
    @ObservationIgnored private var latestWorkspaces: [BotWorkspace] = []
    private nonisolated static let log = Logger(subsystem: "co.caffeinatedcode.hermes", category: "needs-you-widgets")

    /// Earlier: this device's answers, then what settled elsewhere, one entry per question: the
    /// Bot's later revision of a question answered here (it resolves it) doesn't add a second.
    var receipts: [Receipt] {
        let mine = Set(sent.map { "\($0.id.gateway):\($0.id.widget)" })
        return sent + settled.filter { !mine.contains("\($0.id.gateway):\($0.id.widget)") }.map {
            Receipt(request: $0, answer: nil, line: Self.line(for: $0), date: $0.settledAt ?? $0.createdAt)
        }
    }

    /// Whether a waiting question already stands for this chat, so it isn't repeated as a waiting chat.
    func represents(_ session: HermesSession, in workspace: BotWorkspace) -> Bool {
        requests.contains { request in
            request.id.gateway == workspace.id && (request.sessionID == session.id || request.sessionID == session.stableID)
        }
    }

    /// Reads every connected gateway's questions again. A call during a read waits for one more
    /// read, so its caller sees questions at least as new as its call.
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

    private func read(_ workspaces: [BotWorkspace]) async {
        var found: [WidgetRequest] = []
        var done: [WidgetRequest] = []
        var unread: [(name: String, outdated: Bool)] = []
        var seenInstalls: Set<String> = []
        for workspace in workspaces {
            guard let roster = workspace.roster, roster.isConnected else { continue }
            // Two gateways in the app can be the same Hermes: its widgets count once.
            if let install = roster.installID, !seenInstalls.insert(install).inserted { continue }
            let (client, throughBot) = Self.client(for: workspace)
            switch await Self.read(client, gateway: workspace.id) {
            case .read(let open, let recent):
                found += open
                done += recent
            // A Bot runs the plugin but its chat isn't open, so the command ran where the gateway was
            // launched: its questions are unchecked, not missing.
            case .noPlugin where throughBot: unread.append((workspace.bot.name, false))
            case .noPlugin: break
            case .outdated: unread.append((workspace.bot.name, true))
            case .failed: unread.append((workspace.bot.name, false))
            case .cancelled: return
            }
            guard !Task.isCancelled else { return }
        }
        guard !Task.isCancelled else { return }
        // An answer this device just sent reads as open until the Bot claims it.
        let mine = Set(sent.map(\.id))
        let waiting = found.filter { !mine.contains($0.id) }.sorted { $0.createdAt > $1.createdAt }
        let changed = waiting.map(\.id) != requests.map(\.id)
        requests = waiting
        settled = done
        errors = errors.filter { id, _ in requests.contains { $0.id == id } }
        unreadGateways = unread
        hasLoaded = true
        if changed { announceChange() }
    }

    private func announceChange() {
        requestsDidChange?()
        #if HERMES_PUSH
        Task { await PushCenter.shared.applyBadge() }
        #endif
    }

    /// The questions for one gateway's Bots, as Bots → Needs You lists them: those asked by a Bot
    /// in `profiles` (the gateway's own as `default`).
    func requests(in workspace: BotWorkspace, profiles: Set<String>) -> [WidgetRequest] {
        requests.filter { $0.id.gateway == workspace.id && profiles.contains($0.profile ?? "default") }
    }

    /// The questions waiting in a gateway, by the chat key the app counts them under (the badge's
    /// `ShownRequests`), so a chat whose row also waits counts its questions once.
    func shownRequests(in workspace: BotWorkspace) -> [String: [String]] {
        var cards: [String: [String]] = [:]
        for request in requests where request.id.gateway == workspace.id {
            let key = request.sessionID.map { workspace.unreadKey(forStoredSession: $0) } ?? "widget:" + request.id.widget
            cards[key, default: []].append("widget:\(request.id.widget):\(request.id.rev)")
        }
        return cards
    }

    // MARK: Watch

    #if os(iOS)
    /// The Watch's list (`docs/watch.md` §3): every waiting question, read again within the Watch's
    /// budget, each answered there when the card would answer it inline, else opened on the iPhone.
    func watchCards(_ workspaces: [BotWorkspace]) async -> (cards: [WatchCompanion.RequestCard], incomplete: Bool) {
        let read = Task { await refresh(workspaces) }
        let finished = await NeedsYouBoardFeed.finishes(read, within: NeedsYouBoardFeed.watchReadBudget)
        let cards = requests.map { request in
            WatchCompanion.RequestCard(widget: request, source: watchSource(request, in: workspaces))
        }
        return (cards, !finished || !unreadGateways.isEmpty)
    }

    /// A Watch answer: the option it picked, sent as the card sends it, after the same check.
    func answerFromWatch(_ card: WatchCompanion.RequestCard, answer: WatchCompanion.RequestAnswer,
                         app: AppModel) async -> WatchCompanion.AnswerStatus {
        guard let id = card.id.widget else { return .noLongerPending }
        guard let option = card.widgetOption(for: answer) else { return .invalidAnswer }
        guard let request = requests.first(where: { $0.id == id }), request.answersOnWatch,
              WatchCompanion.RequestCard(widget: request, source: card.source) == card else { return .noLongerPending }
        guard await self.answer(request, option: option, app: app) else { return .unavailable }
        return receipts.first { $0.id == id }?.answer == nil ? .noLongerPending : .sent
    }

    private func watchSource(_ request: WidgetRequest, in workspaces: [BotWorkspace]) -> String {
        let bot = workspaces.first { $0.id == request.id.gateway }?.roster?.bot(named: request.profile ?? "default")
        let asker = bot?.title ?? request.botName ?? request.profile ?? String(localized: "Hermes")
        return [asker, request.title ?? (request.isPrivate ? String(localized: "Private request") : nil)]
            .compactMap { $0 }.map(VisibleText.of).joined(separator: " · ")
    }

    #endif

    /// Sends the option at `index` as the question's answer. The widget is read again first, and the
    /// answer goes only while the same revision still waits with the same options; otherwise the card
    /// leaves with "No longer waiting". True when the question no longer waits here.
    @discardableResult
    func answer(_ request: WidgetRequest, option index: Int, app: AppModel) async -> Bool {
        guard request.answering == .inline, request.options.indices.contains(index),
              sending.insert(request.id).inserted else { return false }
        defer { sending.remove(request.id) }
        errors[request.id] = nil
        guard let workspace = app.workspaces[request.id.gateway], let roster = workspace.roster, roster.isConnected else {
            errors[request.id] = String(localized: "Couldn't reach this question's gateway. Try again.")
            return false
        }
        let client = Self.client(for: workspace).client
        do {
            let check = try await client.run("open", ["id": .string(request.id.widget)])
            guard request.isStillAsked(by: WidgetRequest.list(check, gateway: workspace.id).open.first) else {
                settle(request, answer: nil, line: String(localized: "No longer waiting"))
                return true
            }
            guard let payload = WidgetReader.read(try await client.widget(request.id.widget)).payload,
                  let answer = request.answer(option: index, in: payload) else {
                settle(request, answer: nil, line: String(localized: "No longer waiting"))
                return true
            }
            guard let conversation = Self.conversation(for: request, in: workspace) else {
                errors[request.id] = String(localized: "Couldn't find this question's chat. Open it to answer.")
                return false
            }
            guard conversation.canSendWidgetAnswer else {
                errors[request.id] = conversation.widgetNotSentLine
                return false
            }
            // A busy chat would hold the answer in Up Next, where it can be removed unsent; the card
            // stays until the answer really goes.
            guard !(conversation.isWorking || conversation.isFinishing || conversation.isBotTurnOpen || conversation.waitsForChat) else {
                errors[request.id] = String(localized: "This chat is busy. Answer when it's done, or open the chat.")
                return false
            }
            conversation.sendWidgetAnswer(answer)
            settle(request, answer: request.options[index], line: String(localized: "Answer sent from this device"))
            return true
        } catch is CancellationError {
            return false
        } catch {
            Self.log.notice("widget check: \((error as NSError).domain, privacy: .public) \((error as NSError).code, privacy: .public)")
            errors[request.id] = String(localized: "Couldn't check this question. Try again.")
            return false
        }
    }

    /// Opens the question's chat, in the profile that asked it: a Bot's own Bot Chat, hidden or not,
    /// opens as that Bot. The answer happens there, on the widget's card.
    func openChat(_ request: WidgetRequest, app: AppModel, window: UUID?) {
        guard let session = request.sessionID, let workspace = app.workspaces[request.id.gateway] else { return }
        app.select(workspace.id, in: window)
        workspace.openProfileChat(session, profile: request.profile ?? Self.botChatOwner(request, in: workspace), title: request.title)
    }

    private func settle(_ request: WidgetRequest, answer: String?, line: String) {
        requests.removeAll { $0.id == request.id }
        announceChange()
        sent.removeAll { $0.id == request.id }
        sent.insert(Receipt(request: request, answer: answer, line: line, date: .now), at: 0)
        errors[request.id] = nil
    }

    // MARK: Reading

    private enum Read: Sendable {
        case read(open: [WidgetRequest], recent: [WidgetRequest])
        /// No widgets plugin on this gateway: nothing to check (Setup shows the plugin's state).
        case noPlugin
        /// A widgets plugin without `open` (an upstream copy): its questions can't be listed.
        case outdated
        case failed
        case cancelled
    }

    private static func read(_ client: AppWidgetsClient, gateway: UUID) async -> Read {
        do {
            let list = WidgetRequest.list(try await client.run("open", [:]), gateway: gateway)
            return .read(open: list.open, recent: list.recent)
        } catch AppWidgetsClient.Failure.notInstalled {
            return .noPlugin
        } catch AppWidgetsClient.Failure.refused(let reason) where reason.hasPrefix("unknown command") {
            return .outdated
        } catch is CancellationError {
            return .cancelled
        } catch {
            log.notice("widget read: \((error as NSError).domain, privacy: .public) \((error as NSError).code, privacy: .public)")
            return .failed
        }
    }

    /// The plugin's commands about no one chat go through a profile that runs it, as `WidgetStore`
    /// sends them: Hermes itself, else a Bot that has it, through that Bot's open chat. The store is
    /// the Hermes root's, so any profile's copy lists every Bot's questions.
    /// `throughBot` is true when only a Bot runs it and that Bot has no open chat to send through.
    private static func client(for workspace: BotWorkspace) -> (client: AppWidgetsClient, throughBot: Bool) {
        let roster = workspace.roster
        let open = Set((roster?.botConversations ?? [:]).filter { $0.value.runtimeSessionID != nil }.keys)
        let profile = workspace.plugins.survey?.commandProfile(for: .widgets, open: open)
        let bot = profile == "default" ? nil : profile
        let session = bot.flatMap { roster?.botConversations[$0]?.runtimeSessionID }
        let client = AppWidgetsClient(profile: bot, session: session) { method, params in
            guard let roster else { throw CancellationError() }
            return try await roster.request(method, params)
        }
        return (client, bot != nil && session == nil)
    }

    /// The Bot whose canonical Bot Chat asked, when the question came from one.
    private static func botChatOwner(_ request: WidgetRequest, in workspace: BotWorkspace) -> String? {
        guard let session = request.sessionID, let roster = workspace.roster else { return nil }
        return roster.profiles.first { profile in
            profile.canonicalSession.map { $0.id == session || $0.resolvedID == session } == true
        }?.name
    }

    /// The chat the answer goes to: the asking Bot's Bot Chat (hidden ones included, as in the
    /// incident that made this), else the chat by its stored id, in the profile that asked.
    private static func conversation(for request: WidgetRequest, in workspace: BotWorkspace) -> ConversationModel? {
        guard let session = request.sessionID, let roster = workspace.roster else { return nil }
        if let name = botChatOwner(request, in: workspace) {
            return roster.conversation(for: name)
        }
        let conversation = workspace.conversation(forKey: workspace.unreadKey(forStoredSession: session))
        if let profile = request.profile { conversation.scopeToLedgerProfile(profile) }
        return conversation
    }

    private static func line(for request: WidgetRequest) -> String {
        switch (request.state, request.resolution) {
        case (.answered, _): String(localized: "Answered")
        case (.expired, _), (_, "expired"): String(localized: "Expired")
        case (_, "rejected"): String(localized: "Declined")
        case (_, "cancelled"): String(localized: "Cancelled")
        case (_, "failed"): String(localized: "Didn't work")
        case (_, "elsewhere"): String(localized: "Answered elsewhere")
        default: String(localized: "Resolved")
        }
    }
}
