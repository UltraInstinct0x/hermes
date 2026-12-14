import Foundation
import HermesKit
import Observation
import os

/// Routines with Bot Mode (`docs/neo-tasks.md` §10): every scheduled job the gateway has, its own
/// and each Bot's, with pills for Automations, All and each Bot. The gateway's own jobs are read and
/// changed through the same `TasksModel` Routines uses without Bot Mode; each Bot's through that
/// Bot's own `RoutinesModel`, the one its Routines sheet uses, so a switch flips at once and a
/// refusal puts it back the same way here. This model gathers them, keeps the pill and says what
/// couldn't be read.
@MainActor
@Observable
final class RoutineBoardModel {
    /// The gateway's own jobs (`/api/jobs`).
    let tasks = TasksModel()
    private(set) var models: [String: RoutinesModel] = [:]
    private(set) var gaps: Set<TaskFeedCoverage.Gap> = []
    /// Bots the gateway refused as not served on the last check (`ProfileServing`): their routines
    /// don't fire and can't be changed here.
    private(set) var unserved: Set<String> = []
    private(set) var hasLoaded = false
    private(set) var isChecking = false
    private(set) var suggestions: [RoutineSuggestion] = []
    private(set) var suggestionFailure: String?
    private(set) var changingSuggestion: String?
    var pill: RoutineBoard.Pill = .all

    @ObservationIgnored private weak var workspace: BotWorkspace?
    @ObservationIgnored private var reading: Task<Void, Never>?
    @ObservationIgnored private var suggestionRevision = 0
    private nonisolated static let log = Logger(subsystem: "co.caffeinatedcode.hermes", category: "routine-board")

    init(workspace: BotWorkspace) {
        self.workspace = workspace
    }

    private var listedBots: [BotProfile] {
        Array((workspace?.roster?.visibleBots ?? []).prefix(TaskFeedModel.maxBots))
    }

    /// The Bots with a pill: the roster's shown Bots, at most 12 as in Tasks, without the ones the
    /// gateway doesn't serve.
    var bots: [BotProfile] { listedBots.filter { !unserved.contains($0.name) } }

    /// Shown Bots the gateway doesn't serve, for the note under the list.
    var unservedBots: [BotProfile] { listedBots.filter { unserved.contains($0.name) } }

    var pills: [RoutineBoard.Pill] { RoutineBoard.pills(bots: bots.map(\.name)) }

    /// The pill shown: the chosen one while it is still offered.
    var shownPill: RoutineBoard.Pill { pills.contains(pill) ? pill : .all }

    /// Every job, then the pill's.
    var allRows: [RoutineBoard.Row] {
        let names = bots.map(\.name)
        return RoutineBoard.rows(gatewayJobs: tasks.jobs, botLists: models.filter { names.contains($0.key) }.mapValues(\.routines),
                                 bots: names)
    }

    var rows: [RoutineBoard.Row] { RoutineBoard.shown(allRows, pill: shownPill) }

    var showsSuggestions: Bool {
        switch shownPill {
        case .all, .automations: !suggestions.isEmpty || suggestionFailure != nil
        case .bot: false
        }
    }

    var shownGaps: [TaskFeedCoverage.Gap] {
        switch shownPill {
        case .all: TaskFeedCoverage.shown(gaps, bots: bots.map(\.name))
        case .bot(let name): TaskFeedCoverage.shown(gaps, bots: [name])
        case .automations: TaskFeedCoverage.shown(gaps, bots: [])
        }
    }

    /// The first change the gateway refused, said once: the gateway's own job's, else a Bot's.
    var refusal: RoutineBoardRefusal? {
        if let change = tasks.refusal { return RoutineBoardRefusal(bot: nil, change: change) }
        for bot in bots.map(\.name) {
            if let change = models[bot]?.refusal { return RoutineBoardRefusal(bot: bot, change: change) }
        }
        return nil
    }

    func clearRefusal() {
        guard let refusal else { return }
        if let bot = refusal.bot { models[bot]?.refusal = nil } else { tasks.refusal = nil }
    }

    func model(for bot: String) -> RoutinesModel? {
        guard let roster = workspace?.roster else { return nil }
        if let model = models[bot], model.roster === roster { return model }
        let model = RoutinesModel(roster: roster, botName: bot)
        models[bot] = model
        return model
    }

    /// Reads the gateway's jobs and every Bot's again. A call during a read waits for that read.
    func refresh() async {
        if let reading {
            await reading.value
            return
        }
        let task = Task { [weak self] in
            guard let self else { return }
            await read()
        }
        reading = task
        isChecking = true
        await task.value
        reading = nil
        isChecking = false
    }

    /// The gateway's jobs only, while one runs or a Run Now waits (`TasksModel.refreshInterval`).
    func refreshGatewayJobs() async {
        await tasks.load(client: workspace?.client)
        if tasks.loadFailure == nil { gaps.remove(.init(.routines, bot: nil)) }
    }

    func tearDown() {
        reading?.cancel()
        reading = nil
        suggestionRevision += 1
    }

    private func read() async {
        guard let workspace else { return }
        var gaps: Set<TaskFeedCoverage.Gap> = []
        // Offline, a read only says why the list is empty: a list already shown stays.
        if workspace.connection.isOnline || tasks.jobs.isEmpty {
            await tasks.load(client: workspace.client)
            if tasks.loadFailure != nil { gaps.insert(.init(.routines, bot: nil)) }
        }
        guard let roster = workspace.roster, roster.isConnected else {
            self.gaps = gaps
            hasLoaded = true
            return
        }
        async let suggestionsRead: Void = refreshSuggestions(using: suggestionsClient(roster))
        var unserved: Set<String> = []
        for bot in listedBots.map(\.name) {
            guard let model = model(for: bot), !Task.isCancelled else { return }
            await model.load()
            guard case .failed = model.phase else { continue }
            // The Bot's model keeps only the words; the gateway's refusal says whether it serves the Bot.
            do {
                _ = try await roster.routines(for: bot)
                await model.load()
                if case .failed = model.phase { gaps.insert(.init(.routines, bot: bot)) }
            } catch is CancellationError {
                return
            } catch let error where ProfileServing.isUnserved(error) {
                unserved.insert(bot)
            } catch {
                Self.log.notice("routines: \((error as NSError).domain, privacy: .public) \((error as NSError).code, privacy: .public)")
                gaps.insert(.init(.routines, bot: bot))
            }
        }
        self.gaps = gaps
        self.unserved = unserved
        hasLoaded = true
        await suggestionsRead
    }

    func changeSuggestion(_ suggestion: RoutineSuggestion, action: SuggestionAction) async {
        guard changingSuggestion == nil, suggestions.contains(where: { $0.id == suggestion.id }) else { return }
        guard let roster = workspace?.roster, roster.isConnected else {
            suggestionFailure = String(localized: "The gateway isn't connected. Try again when it reconnects.")
            return
        }
        changingSuggestion = suggestion.id
        suggestionRevision += 1
        let revision = suggestionRevision
        suggestionFailure = nil
        defer { changingSuggestion = nil }
        let client = suggestionsClient(roster)
        do {
            switch action {
            case .add: try await client.accept(suggestion.id)
            case .dismiss: try await client.dismiss(suggestion.id)
            }
            guard revision == suggestionRevision else { return }
            suggestions.removeAll { $0.id == suggestion.id }
            if action == .add { await refreshGatewayJobs() }
        } catch RoutineSuggestionsClient.Failure.unavailable {
            guard revision == suggestionRevision else { return }
            suggestions = []
        } catch RoutineSuggestionsClient.Failure.refused("not_found") {
            guard revision == suggestionRevision else { return }
            suggestions.removeAll { $0.id == suggestion.id }
            if action == .add { await refreshGatewayJobs() }
        } catch {
            guard revision == suggestionRevision, !Task.isCancelled else { return }
            suggestionFailure = action == .add ? String(localized: "Couldn't add this suggestion. Try again.")
                : String(localized: "Couldn't dismiss this suggestion. Try again.")
        }
    }

    enum SuggestionAction { case add, dismiss }

    private func suggestionsClient(_ roster: BotRoster) -> RoutineSuggestionsClient {
        RoutineSuggestionsClient { method, params in
            try await roster.request(method, params, timeout: .seconds(20))
        }
    }

    private func refreshSuggestions(using client: RoutineSuggestionsClient) async {
        guard changingSuggestion == nil else { return }
        let revision = suggestionRevision
        do {
            let pending = try await client.list()
            guard revision == suggestionRevision, !Task.isCancelled else { return }
            suggestions = pending
            suggestionFailure = nil
        } catch RoutineSuggestionsClient.Failure.unavailable {
            guard revision == suggestionRevision, !Task.isCancelled else { return }
            suggestions = []
            suggestionFailure = nil
        } catch {
            guard revision == suggestionRevision, !Task.isCancelled else { return }
            suggestionFailure = String(localized: "Couldn't check suggestions.")
        }
    }
}

/// A change the gateway refused: to one of its own jobs (`bot` nil) or to a Bot's.
struct RoutineBoardRefusal: Identifiable {
    let bot: String?
    let change: RefusedChange

    var id: UUID { change.id }
}

extension AppModel {
    /// The gateway's Routines, kept while the app runs (`docs/neo-tasks.md` §10).
    func routineBoard(for workspace: BotWorkspace) -> RoutineBoardModel {
        if let board = neo.routineBoards[workspace.id] { return board }
        let board = RoutineBoardModel(workspace: workspace)
        neo.routineBoards[workspace.id] = board
        return board
    }
}

/// A routine's past run to open as a chat (`docs/neo-tasks.md` §10). It opens in Chats, read in the
/// profile that keeps it, as Tasks opens a run (`TaskFeedModel.openChat`), never through the
/// gateway's own chat API, which answers 404 for a run kept in another profile.
struct RoutineRunOpening {
    let run: CronRun
    let title: String
    /// The routine's Bot: the profile its runs were read in.
    let bot: String

    func open(in workspace: BotWorkspace) {
        guard let session = run.sessionID, let app = workspace.app else { return }
        app.taskFeed(for: workspace).openChat(session, profile: RoutineBoard.chatProfile(of: run, bot: bot), title: title)
    }
}
