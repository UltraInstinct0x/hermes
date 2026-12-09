import Foundation
import HermesKit
import Observation
import os

/// Library's index on this device, one file per gateway (`docs/neo-library.md` §4): metadata only,
/// in Caches beside the chat list's own cache, and removed with the gateway.
nonisolated enum LibraryStore {
    private static func file(_ gateway: UUID) -> URL {
        HermesStorage.cachesRoot
            .appending(path: "Library", directoryHint: .isDirectory)
            .appending(path: "\(gateway.uuidString).json")
    }

    private static let writes = DispatchQueue(label: "dev.supersaiyan.hermesneo.library-index", qos: .utility)

    static func load(_ gateway: UUID) -> LibraryIndex {
        guard let data = try? Data(contentsOf: file(gateway)) else { return LibraryIndex() }
        return LibraryIndex.decode(data)
    }

    static func save(_ index: LibraryIndex, gateway: UUID) {
        guard let data = index.encoded() else { return }
        let url = file(gateway)
        writes.async {
            try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try? data.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        }
    }

    static func remove(_ gateway: UUID) {
        let url = file(gateway)
        writes.async { try? FileManager.default.removeItem(at: url) }
    }
}

/// Library for one gateway (`docs/neo-library.md`): what its chats and Bots made, found in the
/// chats the app reads anyway, and the search over them and the chats. It reads while Library is on
/// screen, now and every minute, and only the chats that moved since they were read.
@MainActor
@Observable
final class LibraryModel {
    /// The profile Library files Hermes's own chats under: they are read through the gateway.
    static let hermesProfile = "default"
    static let refreshInterval: Duration = .seconds(60)
    /// While chats are still waiting to be read (a first build), the next pass comes soon.
    static let backlogInterval: Duration = .seconds(2)

    private(set) var index: LibraryIndex
    /// The index has something to show, or a read finished: the screen stops showing skeletons.
    private(set) var hasLoaded: Bool
    private(set) var isRefreshing = false
    /// Chats that couldn't be read on the last refresh: their items may be missing.
    private(set) var unreadable = 0
    /// Listed chats that changed and are still to be read after the last pass.
    @ObservationIgnored private var backlog = 0

    /// Library's own search: what's typed in its field, or handed over from the chat list.
    var query = "" {
        didSet { if query != oldValue { search.query = query } }
    }
    var scope: LibraryScope = .all {
        didSet { if scope != oldValue { search.filter = Self.chatFilter(scope) } }
    }
    /// The chats it finds, as the chat list's search finds them (`ChatSearch`), Library's own copy.
    let search: ChatSearch
    /// An artifact open over Library's root, or a section's See all.
    var openedArtifact: LibraryEntry?
    var seeAll: LibrarySection?

    @ObservationIgnored private weak var workspace: BotWorkspace?
    @ObservationIgnored private var loop: Task<Void, Never>?
    @ObservationIgnored private var reading: Task<Void, Never>?
    private nonisolated static let log = Logger(subsystem: "dev.supersaiyan.hermesneo", category: "library")

    init(workspace: BotWorkspace) {
        self.workspace = workspace
        let index = LibraryStore.load(workspace.id)
        self.index = index
        hasLoaded = !index.marks.isEmpty
        search = ChatSearch(workspace: workspace)
    }

    /// What Library shows. Without Bot Mode only Hermes's own chats' items: the Bots' can't be read
    /// or opened then, and the index keeps them for when Bot Mode is back.
    var items: [LibraryEntry] {
        guard let workspace, workspace.roster == nil else { return index.items }
        return index.items.filter { $0.profile == Self.hermesProfile }
    }

    /// Items matching the query, for the search view.
    var found: [LibraryEntry] { LibraryQuery.matches(query, in: items) }

    var isSearching: Bool { !query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }

    static func chatFilter(_ scope: LibraryScope) -> ChatSearch.Filter {
        switch scope {
        case .chats: .chats
        case .projects: .projects
        case .bots: .bots
        case .routines: .tasks
        case .all, .artifacts, .media, .files: .all
        }
    }

    // MARK: On screen

    func start() {
        guard loop == nil else { return }
        loop = Task { [weak self] in
            while !Task.isCancelled {
                await self?.refresh()
                let interval = (self?.backlog ?? 0) > 0 ? Self.backlogInterval : Self.refreshInterval
                do { try await Task.sleep(for: interval) } catch { return }
            }
        }
    }

    func stop() {
        loop?.cancel()
        loop = nil
    }

    /// The gateway is going away: nothing more is read or written.
    func tearDown() {
        stop()
        reading?.cancel()
        reading = nil
        workspace = nil
    }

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
        isRefreshing = true
        await task.value
        if reading == task {
            reading = nil
            isRefreshing = false
        }
    }

    // MARK: Reading

    /// Lists the chats (Hermes's from the chat list the app holds; each Bot's Bot Chat and newest
    /// 30, as Tasks reads them), then reads the ones that moved, at most 12 a refresh, their newest 60 rows.
    private func read() async {
        guard let workspace else { return }
        var candidates = workspace.sessions.prefix(LibraryRefresh.chatsPerProfile).map {
            LibraryRefresh.Candidate(profile: Self.hermesProfile, sessionID: $0.id, title: $0.title,
                                     lastActive: $0.lastActive ?? $0.startedAt)
        }
        let roster = workspace.roster
        if let roster, roster.isConnected {
            for bot in roster.visibleBots.filter({ !$0.isDefault }).prefix(LibraryRefresh.maxBots) {
                // The Bot Chat, which a Bot's list leaves out (hidden), from the roster the app has.
                if let chat = bot.canonicalSession {
                    candidates.append(LibraryRefresh.Candidate(profile: bot.name, sessionID: chat.resolvedID, title: chat.title,
                                                               lastActive: chat.lastActive ?? chat.startedAt))
                }
                guard let listed = await Self.recentSessions(roster.backendClient, profile: bot.name) else { continue }
                guard !Task.isCancelled else { return }
                candidates += listed.map {
                    LibraryRefresh.Candidate(profile: bot.name, sessionID: $0.id, title: $0.title,
                                             lastActive: $0.lastActive ?? $0.startedAt)
                }
            }
        }
        var index = self.index
        var unreadable = 0
        let toRead = LibraryRefresh.toRead(candidates, index: index)
        for chat in toRead {
            do {
                let messages: [SessionMessage]
                if chat.profile == Self.hermesProfile {
                    guard let client = workspace.client else { break }
                    messages = try await client.transcript(sessionID: chat.sessionID, limit: LibraryRefresh.rowsPerChat).messages
                } else {
                    guard let roster else { break }
                    messages = try await roster.transcript(storedSessionID: chat.sessionID, profile: chat.profile,
                                                           limit: LibraryRefresh.rowsPerChat).messages
                }
                let found = LibraryScanner.items(in: messages, sessionID: chat.sessionID, profile: chat.profile, chatTitle: chat.title)
                index.apply(found, chat: chat.key, lastActive: chat.lastActive)
            } catch is CancellationError {
                return
            } catch let error where Self.isGone(error) {
                // Deleted since it was listed: nothing of it stays.
                index.apply([], chat: chat.key, lastActive: chat.lastActive)
            } catch {
                guard !Task.isCancelled else { return }
                unreadable += 1
                Self.log.notice("transcript: \((error as NSError).domain, privacy: .public) \((error as NSError).code, privacy: .public)")
            }
        }
        guard !Task.isCancelled, self.workspace != nil else { return }
        if index != self.index {
            self.index = index
            LibraryStore.save(index, gateway: workspace.id)
        }
        self.unreadable = unreadable
        backlog = LibraryRefresh.toRead(candidates, index: index, limit: .max).count - unreadable
        // A first build shows its skeleton until something is found or every chat was read.
        if !index.isEmpty || backlog <= 0 { hasLoaded = true }
    }

    private nonisolated static func recentSessions(_ client: BackendClient, profile: String) async -> [HermesSession]? {
        do {
            return try await client.recentSessions(limit: LibraryRefresh.chatsPerProfile, profile: profile)
        } catch {
            log.notice("sessions: \((error as NSError).domain, privacy: .public) \((error as NSError).code, privacy: .public)")
            return nil
        }
    }

    private static func isGone(_ error: any Error) -> Bool {
        if case BackendClient.Failure.http(404, _)? = error as? BackendClient.Failure { return true }
        if case HermesError.notFound? = error as? HermesError { return true }
        return false
    }

    // MARK: Opening

    /// Opens the chat an item came from: a Bot's own Bot Chat by the Bot's name, any other in
    /// Chats, read in the profile that keeps it (`TaskFeedModel.openChat`'s rule).
    func openChat(_ item: LibraryEntry) {
        openChat(sessionID: item.sessionID, profile: item.profile, title: item.chatTitle)
    }

    func openChat(sessionID: String, profile: String, title: String?) {
        guard let workspace else { return }
        if profile == Self.hermesProfile {
            workspace.sidebarMode = .chats
            var chat = workspace.sessions.first { $0.id == sessionID }
                ?? workspace.session(forKey: workspace.unreadKey(forStoredSession: sessionID))
                ?? HermesSession.opened(id: sessionID)
            if !chat.hasRealTitle { chat.title = title }
            workspace.open(chat)
            // The chat already selected shows its screen again, as a picked row does.
            workspace.showSelection()
            return
        }
        if let bot = workspace.roster?.bot(named: profile),
           bot.canonicalSession.map({ $0.id == sessionID || $0.resolvedID == sessionID }) == true {
            workspace.sidebarMode = .bots
            workspace.pick(.bot(profile))
            return
        }
        workspace.sidebarMode = .chats
        let key = workspace.unreadKey(forStoredSession: sessionID)
        var chat = workspace.session(forKey: key) ?? HermesSession.opened(id: sessionID)
        if !chat.hasRealTitle { chat.title = title }
        workspace.openLedgerChat(chat, profile: profile)
        workspace.showSelection()
    }

    /// A picture, video or file: its chat, with the file in that chat's Inspector, read-only
    /// through the gateway as a reply's file link opens (`GatewayFileLink`). A widget's picture
    /// whose address is relative to its chat's folder, or one on the web, opens its chat, where its
    /// card is.
    func openFile(_ item: LibraryEntry) {
        openChat(item)
        guard item.isAbsolutePath, let conversation = selectedConversation else { return }
        conversation.inspector.openFile(item.ref)
    }

    private var selectedConversation: ConversationModel? {
        guard let workspace else { return nil }
        switch workspace.selection {
        case .session(let key): return workspace.conversation(forKey: key)
        case .bot(let name): return workspace.roster?.conversation(for: name)
        default: return nil
        }
    }

    /// An artifact's latest version, read again from its chat: the index keeps where it is, never
    /// what it says.
    func artifact(_ item: LibraryEntry) async throws -> Artifact? {
        guard let workspace else { return nil }
        let messages: [SessionMessage]
        if item.profile == Self.hermesProfile {
            guard let client = workspace.client else { return nil }
            messages = try await client.transcript(sessionID: item.sessionID, limit: LibraryRefresh.rowsPerChat).messages
        } else {
            guard let roster = workspace.roster else { return nil }
            messages = try await roster.transcript(storedSessionID: item.sessionID, profile: item.profile,
                                                   limit: LibraryRefresh.rowsPerChat).messages
        }
        let replies = messages.enumerated().compactMap { offset, message -> (turnID: String, text: String, at: Date?)? in
            guard message.role == "assistant", message.displayKind != "hidden" else { return nil }
            let text = message.content.text
            return text.isEmpty ? nil : (turnID: message.id.map(String.init) ?? "row\(offset)", text: text, at: message.timestamp)
        }
        return Artifact.collect(from: replies).first { $0.slug == item.ref }
    }
}

extension AppModel {
    /// The gateway's Library, kept while the app runs (`docs/neo-library.md`).
    func library(for workspace: BotWorkspace) -> LibraryModel {
        if let library = neo.libraries[workspace.id] { return library }
        let library = LibraryModel(workspace: workspace)
        neo.libraries[workspace.id] = library
        return library
    }
}
