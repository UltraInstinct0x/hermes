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
/// screen, now and every minute, and only the chats that moved since they were read; and, until
/// every chat is read back to its start (or the bounds), a few older pages each pass, on screen or
/// not, so the past fills in without holding anything up.
@MainActor
@Observable
final class LibraryModel {
    /// The profile Library files Hermes's own chats under: they are read through the gateway.
    static let hermesProfile = "default"
    static let refreshInterval: Duration = .seconds(60)
    /// While chats are still waiting to be read (a first build, or the past), the next pass comes soon.
    static let backlogInterval: Duration = .seconds(2)

    private(set) var index: LibraryIndex
    /// The index has something to show, or a read finished: the screen stops showing skeletons.
    private(set) var hasLoaded: Bool
    private(set) var isRefreshing = false
    /// Chats that couldn't be read on the last refresh: their items may be missing.
    private(set) var unreadable = 0
    /// Listed chats, older pages and list pages still to be read after the last pass.
    private(set) var backlog = 0

    /// Library's own search: what's typed in its field, or handed over from the chat list.
    var query = "" {
        didSet { if query != oldValue { search.query = query } }
    }
    var scope: LibraryScope = .all {
        didSet { if scope != oldValue { search.filter = Self.chatFilter(scope) } }
    }
    /// The Any Bot and Any chat menus.
    var filter = LibraryFilter()
    var layout: LibraryViewLayout {
        didSet { UserDefaults.standard.set(layout.rawValue, forKey: Self.layoutKey) }
    }
    private static let layoutKey = "neo.library.layout"
    private static var persistedLayout: LibraryViewLayout {
        UserDefaults.standard.string(forKey: layoutKey).flatMap(LibraryViewLayout.init(rawValue:)) ?? .grid
    }
    /// The chats it finds, as the chat list's search finds them (`ChatSearch`), Library's own copy.
    let search: ChatSearch
    /// An artifact open over Library.
    var openedArtifact: LibraryEntry?
    let previews = LibraryPreviewCache()

    @ObservationIgnored private weak var workspace: BotWorkspace?
    @ObservationIgnored private var loop: Task<Void, Never>?
    @ObservationIgnored private var reading: Task<Void, Never>?
    /// Library (or the chat list's search) is on screen: the minute refresh keeps going.
    @ObservationIgnored private var onScreen = false
    private nonisolated static let log = Logger(subsystem: "dev.supersaiyan.hermesneo", category: "library")

    init(workspace: BotWorkspace) {
        self.workspace = workspace
        let index = LibraryStore.load(workspace.id)
        self.index = index
        hasLoaded = !index.marks.isEmpty
        layout = Self.persistedLayout
        search = ChatSearch(workspace: workspace)
    }

    /// What Library shows, through the Any Bot and Any chat menus. Bots' items stay while Bot Mode
    /// is down: they were found before, and open again when it's back.
    var items: [LibraryEntry] { index.items.filter(filter.keeps) }

    /// Every item, for the menus' own lists.
    var allItems: [LibraryEntry] { index.items }

    /// Items matching the query, for the search view.
    var found: [LibraryEntry] { LibraryQuery.matches(query, in: items) }

    var isSearching: Bool { !query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }

    static func chatFilter(_ scope: LibraryScope) -> ChatSearch.Filter {
        switch scope {
        case .chats: .chats
        case .projects: .projects
        case .bots: .bots
        case .routines: .tasks
        case .all, .artifacts, .media, .files, .links: .all
        }
    }

    // MARK: On screen

    /// Library is on screen: read now and every minute. Reading the past goes on after it leaves.
    func start() {
        let persistedLayout = Self.persistedLayout
        if layout != persistedLayout { layout = persistedLayout }
        if !onScreen { previews.invalidateFiles() }
        onScreen = true
        guard loop == nil else { return }
        loop = Task { [weak self] in
            while !Task.isCancelled {
                await self?.refresh()
                guard let self else { return }
                if !self.onScreen, self.backlog <= 0 { break }
                let interval = self.backlog > 0 ? Self.backlogInterval : Self.refreshInterval
                do { try await Task.sleep(for: interval) } catch { break }
            }
            self?.loop = nil
        }
    }

    /// Off screen: the minute refresh stops; the past is still read until it's done.
    func stop() {
        onScreen = false
        previews.cancelLoads()
    }

    /// The gateway is going away: nothing more is read or written.
    func tearDown() {
        onScreen = false
        previews.clear()
        loop?.cancel()
        loop = nil
        reading?.cancel()
        reading = nil
        workspace = nil
    }

    func refreshFromPull() async {
        previews.invalidateFiles()
        previews.retryLinks()
        await refresh()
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

    /// One pass (`docs/neo-library.md` §2): list the chats (Hermes's from the chat list the app
    /// holds; each Bot's Bot Chat and its newest 30, then a page further back), read the newest page
    /// of the ones that moved, then a few older pages of chats not yet read back to their start.
    private func read() async {
        guard let workspace else { return }
        var index = self.index
        var unreadable = 0
        var candidates = workspace.sessions.filter { LibraryRefresh.lists(source: $0.source) }.map {
            LibraryRefresh.Candidate(profile: Self.hermesProfile, sessionID: $0.id, title: $0.title,
                                     lastActive: $0.lastActive ?? $0.startedAt)
        }
        let roster = workspace.roster
        var profiles: [String] = []
        if let roster, roster.isConnected {
            for bot in roster.visibleBots.filter({ !$0.isDefault }).prefix(LibraryRefresh.maxBots) {
                profiles.append(bot.name)
                // The Bot Chat, which a Bot's list leaves out (hidden), from the roster the app has.
                if let chat = bot.canonicalSession {
                    candidates.append(LibraryRefresh.Candidate(profile: bot.name, sessionID: chat.resolvedID, title: chat.title,
                                                               lastActive: chat.lastActive ?? chat.startedAt))
                }
                guard let listed = await Self.recentSessions(roster.backendClient, profile: bot.name, offset: 0) else { continue }
                guard !Task.isCancelled else { return }
                candidates += Self.candidates(listed, profile: bot.name)
                if index.lists[bot.name] == nil {
                    index.listed(profile: bot.name, offset: 0, count: listed.count, pageSize: LibraryRefresh.chatsPerProfile)
                }
            }
            // Each Bot's list further back, a page or two a pass.
            for (profile, offset) in LibraryBackfill.nextLists(index, profiles: profiles) {
                guard let listed = await Self.recentSessions(roster.backendClient, profile: profile, offset: offset) else { continue }
                guard !Task.isCancelled else { return }
                index.know(Self.candidates(listed, profile: profile).map(\.chat))
                index.listed(profile: profile, offset: offset, count: listed.count, pageSize: LibraryRefresh.chatsPerProfile)
            }
        }
        index.know(candidates.map(\.chat))
        // Every chat known, the ones listed earlier included: read the newest page of those that moved.
        let known = candidates + index.chats.values.map {
            LibraryRefresh.Candidate(profile: $0.profile, sessionID: $0.sessionID, title: $0.title, lastActive: $0.lastActive)
        }
        let readable = known.filter { $0.profile == Self.hermesProfile || roster?.isConnected == true }
        for chat in LibraryRefresh.toRead(readable, index: index) {
            do {
                let messages = try await page(chat.profile, chat.sessionID, limit: LibraryRefresh.rowsPerChat, offset: 0)
                let found = LibraryScanner.items(in: messages, sessionID: chat.sessionID, profile: chat.profile, chatTitle: chat.title)
                index.apply(found, chat: chat.key, lastActive: chat.lastActive, rows: messages.count,
                            reachedStart: messages.count < LibraryRefresh.rowsPerChat)
            } catch is CancellationError {
                return
            } catch let error where Self.isGone(error) {
                // Deleted since it was listed: nothing of it stays.
                index.forget(chat: chat.key)
            } catch {
                guard !Task.isCancelled else { return }
                unreadable += 1
                Self.log.notice("transcript: \((error as NSError).domain, privacy: .public) \((error as NSError).code, privacy: .public)")
            }
        }
        // The past: older pages of chats read once, newest chats first.
        for chat in LibraryBackfill.next(index) where chat.profile == Self.hermesProfile || roster?.isConnected == true {
            let offset = index.depths[chat.key]?.rows ?? 0
            do {
                let messages = try await page(chat.profile, chat.sessionID, limit: LibraryBackfill.pageRows, offset: offset)
                let found = LibraryScanner.items(in: messages, sessionID: chat.sessionID, profile: chat.profile, chatTitle: chat.title)
                index.applyOlder(found, chat: chat.key, rows: messages.count, reachedStart: messages.count < LibraryBackfill.pageRows)
            } catch is CancellationError {
                return
            } catch let error where Self.isGone(error) {
                index.forget(chat: chat.key)
            } catch {
                guard !Task.isCancelled else { return }
                unreadable += 1
            }
        }
        guard !Task.isCancelled, self.workspace != nil else { return }
        if index != self.index {
            self.index = index
            LibraryStore.save(index, gateway: workspace.id)
        }
        self.unreadable = unreadable
        backlog = LibraryBackfill.remaining(index, candidates: readable, profiles: profiles) - unreadable
        // A first build shows its skeleton until something is found or every chat was read.
        if !index.isEmpty || backlog <= 0 { hasLoaded = true }
    }

    /// A page of a chat's rows, `offset` rows back from its newest, oldest first.
    private func page(_ profile: String, _ sessionID: String, limit: Int, offset: Int) async throws -> [SessionMessage] {
        guard let workspace else { throw CancellationError() }
        if profile == Self.hermesProfile {
            guard let client = workspace.client else { throw CancellationError() }
            return try await client.transcript(sessionID: sessionID, limit: limit, offset: offset).messages
        }
        guard let roster = workspace.roster else { throw CancellationError() }
        return try await roster.transcript(storedSessionID: sessionID, profile: profile, limit: limit, offset: offset).messages
    }

    private static func candidates(_ listed: [HermesSession], profile: String) -> [LibraryRefresh.Candidate] {
        listed.filter { LibraryRefresh.lists(source: $0.source) }.map {
            LibraryRefresh.Candidate(profile: profile, sessionID: $0.id, title: $0.title, lastActive: $0.lastActive ?? $0.startedAt)
        }
    }

    /// A page of a Bot's chats, newest activity first, without its routine runs (`exclude_sources=cron`,
    /// as Hermes Desktop's recents).
    private nonisolated static func recentSessions(_ client: BackendClient, profile: String, offset: Int) async -> [HermesSession]? {
        do {
            return try await client.recentSessions(limit: LibraryRefresh.chatsPerProfile, offset: offset,
                                                   excludingSources: ["cron"], profile: profile)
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
    /// whose address is relative to its chat's folder, one on the web, or a file the person
    /// attached without a path, opens its chat, where it is. It opens where its card in the reply
    /// opens it (`docs/neo-desktop-surface.md` §2): a page or PDF in the Preview, a picture or video
    /// as media, anything else as text; a page a reply previews by a path in its chat's folder too.
    func openFile(_ item: LibraryEntry) {
        openChat(item)
        let file = ReplyFile(path: item.ref)
        guard item.isAbsolutePath || file.kind == .page, let conversation = selectedConversation else { return }
        conversation.inspector.openReplyFile(file)
    }

    private var selectedConversation: ConversationModel? {
        guard let workspace else { return nil }
        switch workspace.selection {
        case .session(let key): return workspace.conversation(forKey: key)
        case .bot(let name): return workspace.roster?.conversation(for: name)
        default: return nil
        }
    }

    /// An artifact's latest version, read again from its chat a page at a time, as far back as
    /// Library reads: the index keeps where it is, never what it says.
    func artifact(_ item: LibraryEntry) async throws -> Artifact? {
        var offset = 0
        while offset < LibraryBackfill.maxRowsPerChat {
            try Task.checkCancellation()
            let messages = try await page(item.profile, item.sessionID, limit: LibraryBackfill.pageRows, offset: offset)
            let replies = messages.enumerated().compactMap { index, message -> (turnID: String, text: String, at: Date?)? in
                guard message.role == "assistant", message.displayKind != "hidden" else { return nil }
                let text = message.content.text
                return text.isEmpty ? nil : (turnID: message.id.map(String.init) ?? "row\(offset + index)", text: text, at: message.timestamp)
            }
            if let found = Artifact.collect(from: replies).first(where: { $0.slug == item.ref }) { return found }
            guard messages.count == LibraryBackfill.pageRows else { return nil }
            offset += messages.count
        }
        return nil
    }

    func previewFile(_ item: LibraryEntry, maxBytes: Int) async throws -> Data? {
        guard let backend = workspace?.roster?.boardClient else { return nil }
        return try await backend.libraryPreviewData(item.ref, profile: item.profile, maxBytes: maxBytes)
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
