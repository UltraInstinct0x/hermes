import HermesKit
import HermesPush
import ImageIO
import LinkPresentation
import Observation
import PDFKit
import SwiftUI
import UniformTypeIdentifiers
import WebKit

/// How Library reaches the iPhone nav (`docs/neo-library.md` §3): a chat it opens stays over
/// Library in slot 3, and the chat list's search hands its results over to it. Nil on iPad and Mac,
/// where Library is a sidebar row and a chat opens beside it.
struct LibraryNavigation {
    /// The next chat picked opens over Library.
    let expectChatOverLibrary: () -> Void
    /// Slot 3 shows Library at its root, whatever is pinned there, until the nav opens it again.
    let showLibrary: () -> Void
}

extension EnvironmentValues {
    @Entry var libraryNavigation: LibraryNavigation?
}

/// What a tap in Library's results asks for.
enum LibraryPick {
    case hit(ChatSearch.Hit)
    case project(String)
    case item(LibraryEntry)
}

/// Library (`docs/neo-library.md`): what the chats and Bots made, newest first by section, and a
/// search over it and the chats. The root of slot 3 on iPhone; a sidebar row on iPad and Mac.
///
/// The shared Composer filters the Library index, including results handed off from Chats.
struct LibraryScreen: View {
    let workspace: BotWorkspace
    var showsBack = false

    @Environment(AppModel.self) private var app
    @Environment(WindowRouter.self) private var router: WindowRouter?
    @Environment(\.libraryNavigation) private var navigation
    @Environment(\.openURL) private var openURL
    #if os(iOS)
    @Environment(\.horizontalSizeClass) private var sizeClass
    #endif

    private var library: LibraryModel { app.library(for: workspace) }

    private var isCompact: Bool {
        #if os(iOS)
        sizeClass == .compact
        #else
        false
        #endif
    }

    var body: some View {
        @Bindable var library = library
        List {
            if library.isSearching {
                LibraryResults(workspace: workspace, library: library, search: library.search, query: library.query,
                               scope: $library.scope, place: .search) { pick in
                    open(pick)
                }
            } else {
                LibraryScopeChips(scope: $library.scope, workspace: workspace, place: .browse,
                                  counts: [:], chatCount: nil)
                    .modifier(SidebarRowInsets())
                LibraryFilterMenus(workspace: workspace, library: library)
                    .modifier(SidebarRowInsets())
                browse
            }
            #if os(iOS)
            NeoHeaderListTapRow()
            #endif
        }
        #if os(iOS)
        .neoScreenHeader("Library", id: "library.header", enabled: isCompact, showsBack: showsBack) {
            NeoInlineGatewayActions(workspace: workspace, identifier: "library")
        }
        #endif
        .neoComposer(workspace: workspace, place: .library, query: $library.query)
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .background(Theme.canvas)
        .environment(\.references, ReferenceContext(workspace: workspace))
        .navigationTitle("Library")
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .accessibilityIdentifier("library.screen")
        .refreshable { await library.refreshFromPull() }
        .onAppear { library.start() }
        .onDisappear { library.stop() }
        .onChange(of: workspace.roster?.isConnected) { _, connected in
            if connected == true { Task { await library.refresh() } }
        }
        .navigationDestination(item: $library.openedArtifact) { item in
            LibraryArtifactPage(workspace: workspace, library: library, item: item)
        }
        .navigationDestination(for: LibrarySection.self) { section in
            LibrarySectionPage(workspace: workspace, library: library, section: section) { open(.item($0)) }
        }
    }

    // MARK: Browse

    /// The pill browse shows: Chats and the chat list's own filters are search's only.
    private var browseScope: LibraryScope {
        LibraryScope.offered(.browse).contains(library.scope) ? library.scope : .all
    }

    @ViewBuilder
    private var browse: some View {
        if workspace.roster == nil {
            let status = GatewaySetup.needsBotMode(id: "library.\(workspace.id)", title: String(localized: "Library"), workspace.setup.facts)
            SetupNote(status: status, actionTitle: status.fix?.title) {
                router?.sheet = .editGateway(workspace.bot)
            }
            .modifier(SidebarRowInsets())
            .accessibilityIdentifier("library.unlinked")
            Text("Without Bot Mode, Library reads Hermes's own chats only, and files can't be opened. What Bots made before stays.")
                .font(.footnote)
                .foregroundStyle(Theme.secondaryText)
                .modifier(SidebarRowInsets())
        }
        if !library.hasLoaded {
            ShimmerText(text: String(localized: "Looking through your chats"), tone: .row)
                .padding(.top, 8)
                .modifier(SidebarRowInsets())
            SkeletonRows(count: 4)
                .modifier(SidebarRowInsets())
        } else if library.items.isEmpty {
            LibraryEmptyNote(filtered: !library.filter.isAny)
                .modifier(SidebarRowInsets())
        } else if let section = browseScope.section {
            // One pill: that section, all of it.
            let all = LibraryQuery.section(section, in: library.items)
            if all.isEmpty {
                LibraryEmptyNote(filtered: true).modifier(SidebarRowInsets())
            } else {
                LibrarySectionItems(workspace: workspace, library: library, section: section, items: all, layout: library.layout) { open(.item($0)) }
            }
        } else {
            ForEach(LibrarySection.browseOrder, id: \.self) { section in
                let all = LibraryQuery.section(section, in: library.items)
                if !all.isEmpty {
                    LibrarySectionHeader(section: section, count: all.count)
                    LibrarySectionItems(workspace: workspace, library: library, section: section,
                                        items: Array(all.prefix(LibraryQuery.browseLimit(section, layout: library.layout))),
                                        layout: library.layout) { open(.item($0)) }
                }
            }
        }
        if library.backlog > 0, library.hasLoaded {
            // Reading the past: one quiet line, no spinner (AGENTS.md, live and loading indicators).
            ShimmerText(text: String(localized: "Reading older chats"), font: .footnote, tone: .row)
                .padding(.vertical, 6)
                .modifier(SidebarRowInsets())
                .accessibilityIdentifier("library.readingBack")
        }
        if library.unreadable > 0 {
            Text(library.unreadable == 1 ? String(localized: "Couldn't read 1 chat. Pull to try again.")
                 : String(localized: "Couldn't read \(library.unreadable) chats. Pull to try again."))
                .font(.footnote)
                .foregroundStyle(Theme.warning)
                .modifier(SidebarRowInsets())
                .accessibilityIdentifier("library.unreadable")
        }
    }

    // MARK: Opening

    private func open(_ pick: LibraryPick) {
        switch pick {
        case .hit(let hit):
            navigation?.expectChatOverLibrary()
            workspace.open(hit)
        case .project(let id):
            workspace.pick(.project(id))
        case .item(let item):
            switch item.kind {
            case .artifact:
                library.openedArtifact = item
            case .link:
                // A link a reply gave goes to the web only (`WebLink`).
                if let url = URL(string: item.ref), WebLink.isWeb(url) { openURL(url) }
            case .picture, .video, .file:
                navigation?.expectChatOverLibrary()
                library.openFile(item)
            }
        }
    }
}

/// The Any Bot and Any chat menus under the pills: what Library shows narrows to one Bot, one chat,
/// or both.
struct LibraryFilterMenus: View {
    let workspace: BotWorkspace
    @Bindable var library: LibraryModel

    var body: some View {
        HStack(spacing: 8) {
            Menu {
                Button {
                    library.filter = LibraryFilter()
                } label: {
                    selectable(String(localized: "Any Bot"), selected: library.filter.profile == nil)
                }
                ForEach(LibraryFilter.profiles(in: library.allItems), id: \.self) { profile in
                    Button {
                        library.filter = LibraryFilter(profile: profile)
                    } label: {
                        selectable(LibraryLine.botName(profile, workspace: workspace), selected: library.filter.profile == profile)
                    }
                }
            } label: {
                chip(library.filter.profile.map { LibraryLine.botName($0, workspace: workspace) } ?? String(localized: "Any Bot"),
                     on: library.filter.profile != nil)
            }
            .accessibilityIdentifier("library.filter.bot")
            Menu {
                Button {
                    library.filter.chatKey = nil
                } label: {
                    selectable(String(localized: "Any chat"), selected: library.filter.chatKey == nil)
                }
                ForEach(LibraryFilter.chats(in: library.allItems, profile: library.filter.profile), id: \.key) { chat in
                    Button {
                        library.filter.chatKey = chat.key
                    } label: {
                        selectable(LibraryLine.chatName(chat.title), selected: library.filter.chatKey == chat.key)
                    }
                }
            } label: {
                chip(chosenChat ?? String(localized: "Any chat"), on: library.filter.chatKey != nil)
            }
            .accessibilityIdentifier("library.filter.chat")
            Spacer(minLength: 0)
            LibraryLayoutToggle(layout: $library.layout, inFilterBar: true)
        }
        .menuIndicator(.hidden)
        .padding(.bottom, 2)
    }

    private var chosenChat: String? {
        guard let key = library.filter.chatKey else { return nil }
        return LibraryLine.chatName(library.allItems.first { $0.chatKey == key }?.chatTitle)
    }

    @ViewBuilder
    private func selectable(_ title: String, selected: Bool) -> some View {
        if selected {
            Label(title, systemImage: "checkmark")
        } else {
            Text(title)
        }
    }

    private func chip(_ title: String, on: Bool) -> some View {
        HStack(spacing: 4) {
            Text(title).lineLimit(1)
            Image(systemName: "chevron.down")
                .font(.caption2.weight(.bold))
                .accessibilityHidden(true)
        }
        .font(.subheadline.weight(on ? .semibold : .medium))
        .foregroundStyle(on ? Theme.inkForeground : Theme.primaryText)
        .padding(.horizontal, 12)
        .frame(height: 34)
        .background(on ? Theme.ink : Theme.controlFill, in: Capsule())
        .frame(minHeight: 44)
        .contentShape(Capsule())
    }
}

private struct LibraryLayoutToggle: View {
    @Binding var layout: LibraryViewLayout
    var inFilterBar = false

    private var label: LocalizedStringKey { layout == .grid ? "Show as list" : "Show as grid" }
    private var symbol: String { layout == .grid ? "list.bullet" : "square.grid.2x2" }

    var body: some View {
        Group {
            if inFilterBar {
                Button(action: toggle) {
                    Image(systemName: symbol)
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(Theme.primaryText)
                        .frame(width: 34, height: 34)
                        .background(Theme.controlFill, in: Circle())
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            } else {
                Button(label, systemImage: symbol, action: toggle)
            }
        }
        .accessibilityLabel(Text(label))
        .accessibilityIdentifier("library.layoutToggle")
    }

    private func toggle() {
        layout = layout == .grid ? .list : .grid
    }
}

/// Nothing found in the chats yet, or nothing for the chosen Bot, chat or pill.
private struct LibraryEmptyNote: View {
    var filtered = false

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Label(filtered ? "Nothing here for this choice" : "Nothing here yet", systemImage: "books.vertical")
                .font(.subheadline.weight(.medium))
            Text(filtered ? "Try Any Bot and Any chat, or All."
                 : "Pictures, videos, artifacts, files and links from your chats and Bots show here.")
                .font(.subheadline)
                .foregroundStyle(Theme.secondaryText)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .surface(radius: Theme.Radius.card)
        .padding(.vertical, 8)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("library.empty")
    }
}

/// A section's name, its count and See all.
struct LibrarySectionHeader: View {
    let section: LibrarySection
    let count: Int
    var showsSeeAll = true
    var seeAll: (() -> Void)?

    var body: some View {
        HStack(alignment: .firstTextBaseline) {
            Text(section.title)
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(Theme.primaryText)
                .accessibilityAddTraits(.isHeader)
            Spacer(minLength: 8)
            if showsSeeAll {
                Group {
                    if let seeAll {
                        Button("See All", action: seeAll)
                    } else {
                        NavigationLink("See All", value: section)
                    }
                }
                    .font(.subheadline)
                    .foregroundStyle(Theme.secondaryText)
                    .buttonStyle(.plain)
                    .frame(minHeight: 44)
                    .contentShape(Rectangle())
                    .accessibilityLabel(String(localized: "See All \(section.title), \(count)"))
                    .accessibilityIdentifier("library.seeAll.\(section.rawValue)")
            }
        }
        .padding(.top, 10)
        .frame(minHeight: 44)
        .modifier(SidebarRowInsets())
    }
}

extension LibrarySection {
    var title: String {
        switch self {
        case .chats: String(localized: "Chats")
        case .artifacts: String(localized: "Artifacts")
        case .media: String(localized: "Media")
        case .files: String(localized: "Files")
        case .links: String(localized: "Links")
        }
    }
}

extension LibraryScope {
    var title: String {
        switch self {
        case .all: String(localized: "All")
        case .chats: String(localized: "Chats")
        case .projects: String(localized: "Projects")
        case .bots: String(localized: "Bots")
        case .routines: String(localized: "Routines")
        case .artifacts: String(localized: "Artifacts")
        case .media: String(localized: "Media")
        case .files: String(localized: "Files")
        case .links: String(localized: "Links")
        }
    }
}

/// A section's items: media as tiles, the rest as preview cards or rows.
struct LibrarySectionItems: View {
    let workspace: BotWorkspace
    let library: LibraryModel
    let section: LibrarySection
    let items: [LibraryEntry]
    let layout: LibraryViewLayout
    let open: (LibraryEntry) -> Void

    var body: some View {
        if section == .media {
            // Three across, as the design has them.
            LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 6), count: 3), spacing: 6) {
                ForEach(items) { item in
                    LibraryMediaTile(workspace: workspace, item: item) { open(item) }
                }
            }
            .padding(.vertical, 4)
            .modifier(SidebarRowInsets())
        } else if layout == .grid {
            LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 10, alignment: .top), count: 2), spacing: 10) {
                ForEach(items) { item in
                    LibraryGridCard(workspace: workspace, library: library, item: item) { open(item) }
                }
            }
            .padding(.vertical, 4)
            .modifier(SidebarRowInsets())
        } else {
            ForEach(items) { item in
                LibraryEntryRow(workspace: workspace, library: library, item: item) { open(item) }
            }
        }
    }
}

/// Where an item came from (`docs/neo-library.md` §1): "HTML · v2 · Weekly summary · Hermes" for an
/// artifact, "Research Buddy · Reading list" for a file, "From you · Trip" for one the person attached.
enum LibraryLine {
    static func detail(_ item: LibraryEntry, workspace: BotWorkspace) -> String {
        var parts: [String] = []
        switch item.kind {
        case .artifact:
            parts.append(LibraryFormat.name(item.format))
            parts.append(String(localized: "v\(item.versions)"))
            if let chat = chatPart(item, workspace: workspace) { parts.append(chat) }
            parts.append(botName(item.profile, workspace: workspace))
        case .link:
            parts.append(item.format)
            parts.append(place(item, workspace: workspace))
        case .picture, .video, .file:
            parts.append(place(item, workspace: workspace))
        }
        return parts.joined(separator: " · ")
    }

    /// Who it's from, then the chat: the Bot (Hermes for Hermes's own chats) or "From you".
    static func place(_ item: LibraryEntry, workspace: BotWorkspace) -> String {
        let from = item.fromPerson ? String(localized: "From you") : botName(item.profile, workspace: workspace)
        return [from, chatPart(item, workspace: workspace)].compactMap { $0 }.joined(separator: " · ")
    }

    /// The chat's title; none for a Bot's own Bot Chat, which the Bot's name already says.
    private static func chatPart(_ item: LibraryEntry, workspace: BotWorkspace) -> String? {
        if item.profile != LibraryModel.hermesProfile,
           let chat = workspace.roster?.bot(named: item.profile)?.canonicalSession,
           chat.id == item.sessionID || chat.resolvedID == item.sessionID {
            return nil
        }
        return chatName(item.chatTitle)
    }

    static func chatName(_ title: String?) -> String {
        title.map { VisibleText.of($0) }.flatMap { $0.isEmpty ? nil : $0 } ?? String(localized: "Untitled chat")
    }

    static func botName(_ profile: String, workspace: BotWorkspace) -> String {
        guard profile != LibraryModel.hermesProfile else { return String(localized: "Hermes") }
        return VisibleText.of(workspace.roster?.bot(named: profile)?.title ?? profile)
    }

    static func kindName(_ item: LibraryEntry) -> String {
        switch item.kind {
        case .artifact: String(localized: "Artifact")
        case .picture: String(localized: "Picture")
        case .video: String(localized: "Video")
        case .file: String(localized: "File")
        case .link: String(localized: "Link")
        }
    }

    static func itemLabel(_ item: LibraryEntry, workspace: BotWorkspace) -> String {
        let when = item.at.map { ", " + Formatting.relativePhrase($0) } ?? ""
        return "\(kindName(item)), \(VisibleText.of(item.title)), \(detail(item, workspace: workspace))\(when)"
    }

    static func openHint(_ item: LibraryEntry) -> String {
        switch item.kind {
        case .artifact: String(localized: "Opens the artifact.")
        case .link: String(localized: "Opens the page in your browser.")
        case .picture, .video, .file: String(localized: "Opens it in its chat.")
        }
    }

    static func symbol(_ item: LibraryEntry) -> String {
        switch item.kind {
        case .artifact:
            switch item.format {
            case "html", "svg": "chevron.left.forwardslash.chevron.right"
            case "table": "tablecells"
            case "markdown": "doc.text"
            default: "curlybraces"
            }
        case .picture: "photo"
        case .video: "play.rectangle"
        case .file: "doc"
        case .link: "link"
        }
    }
}

/// An artifact, a file or a link: its thumbnail, its name, where it came from and when.
struct LibraryEntryRow: View {
    let workspace: BotWorkspace
    let library: LibraryModel
    let item: LibraryEntry
    let action: () -> Void

    var body: some View {
        let title = VisibleText.of(item.title)
        let detail = LibraryLine.detail(item, workspace: workspace)
        SidebarRow(isSelected: false, height: 56, action: action) {
            HStack(spacing: 12) {
                LibraryRowThumbnail(item: item, preview: library.previews.content(for: item))
                VStack(alignment: .leading, spacing: 2) {
                    HStack(alignment: .firstTextBaseline) {
                        Text(title)
                            .font(.body.weight(.semibold))
                            .lineLimit(1)
                        Spacer(minLength: 4)
                        if let at = item.at {
                            Text(LibraryFormat.stamp(at))
                                .font(.footnote)
                                .foregroundStyle(Theme.secondaryText)
                        }
                    }
                    Text(detail)
                        .font(.footnote)
                        .foregroundStyle(Theme.secondaryText)
                        .lineLimit(1)
                }
            }
            .padding(.vertical, 6)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(LibraryLine.itemLabel(item, workspace: workspace))
        .accessibilityAddTraits(.isButton)
        .accessibilityHint(LibraryLine.openHint(item))
        .accessibilityIdentifier("library.item.\(item.kind.rawValue)")
        .modifier(LibraryPreviewLoading(workspace: workspace, library: library, item: item, imagesOnly: true))
    }
}

// MARK: Previews

private extension LibraryFileCategory {
    var title: String {
        switch self {
        case .documents: String(localized: "Documents")
        case .markdown: String(localized: "Markdown")
        case .code: String(localized: "Code")
        case .data: String(localized: "Data")
        case .archives: String(localized: "Archives")
        case .other: String(localized: "Other")
        }
    }

    var symbol: String {
        switch self {
        case .documents: "doc.text"
        case .markdown: "text.alignleft"
        case .code: "chevron.left.forwardslash.chevron.right"
        case .data: "tablecells"
        case .archives: "archivebox"
        case .other: "doc"
        }
    }
}

private enum LibraryPreviewStyle {
    case document, markdown, code, table, web, archive, generic
    case link(String)

    init(_ item: LibraryEntry) {
        switch item.kind {
        case .file:
            switch item.format.lowercased() {
            case "html", "htm", "svg":
                self = .web
            default:
                self = switch LibraryFileCategory.category(for: item.format) {
                case .documents: .document
                case .markdown: .markdown
                case .code: .code
                case .data: .table
                case .archives: .archive
                case .other: .generic
                }
            }
        case .artifact:
            self = switch item.format {
            case "html", "svg": .web
            case "table": .table
            case "markdown": .markdown
            default: .code
            }
        case .link: self = .link(item.format)
        case .picture, .video: self = .generic
        }
    }

    var tint: Color {
        switch self {
        case .document: .blue
        case .markdown: .indigo
        case .code: .purple
        case .table: .green
        case .web: .teal
        case .archive: .orange
        case .generic: Theme.secondaryText
        case .link(let host): Self.hostTint(host)
        }
    }

    private static func hostTint(_ host: String) -> Color {
        let tints: [Color] = [.blue, .indigo, .purple, .teal]
        let index = host.utf8.reduce(0) { ($0 + Int($1)) % tints.count }
        return tints[index]
    }

    var symbol: String {
        switch self {
        case .document: LibraryFileCategory.documents.symbol
        case .markdown: LibraryFileCategory.markdown.symbol
        case .code: LibraryFileCategory.code.symbol
        case .table: LibraryFileCategory.data.symbol
        case .web: "macwindow"
        case .archive: LibraryFileCategory.archives.symbol
        case .generic: LibraryFileCategory.other.symbol
        case .link: "globe"
        }
    }
}

enum LibraryCardContent {
    case image(PlatformImage, layout: ImageLayout)
    case text([String])
    case table(String, separator: Character)
    case link(LinkPreview)

    enum ImageLayout {
        case page, diagram, website
    }

    struct LinkPreview {
        let title: String?
        let image: PlatformImage?
        let icon: PlatformImage?
    }
}

@Observable
final class LibraryPreviewCache {
    private struct Revision: Equatable {
        let date: Date?
        let versions: Int
        let kind: LibraryEntry.Kind

        init(_ item: LibraryEntry) {
            date = item.at
            versions = item.versions
            kind = item.kind
        }
    }

    private struct Cached {
        let revision: Revision
        let content: LibraryCardContent
    }

    private struct Load {
        let revision: Revision
        let token: UUID
        let task: Task<Void, Never>
    }

    private var cached: [String: Cached] = [:]
    private(set) var fileGeneration = 0
    private(set) var linkGeneration = 0
    @ObservationIgnored private var oldestFirst: [String] = []
    @ObservationIgnored private var inFlight: [String: Load] = [:]
    @ObservationIgnored private var lanes: [Task<Void, Never>?] = [nil, nil, nil]
    @ObservationIgnored private var nextLane = 0

    func content(for item: LibraryEntry) -> LibraryCardContent? {
        guard let preview = cached[item.id], preview.revision == Revision(item) else { return nil }
        return preview.content
    }

    func load(_ item: LibraryEntry, library: LibraryModel) async {
        guard !Task.isCancelled, let source = LibraryPreviewSource(item: item), content(for: item) == nil else { return }
        let id = item.id
        let revision = Revision(item)
        if let existing = inFlight[id], existing.revision == revision {
            await existing.task.value
            return
        }
        inFlight[id]?.task.cancel()
        let token = UUID()
        let previous = lanes[nextLane]
        let task = Task { [weak self, weak library] in
            defer {
                if self?.inFlight[id]?.token == token { self?.inFlight[id] = nil }
            }
            await previous?.value
            guard !Task.isCancelled, let library, let preview = try? await Self.read(item, source: source, library: library),
                  !Task.isCancelled, let self, inFlight[id]?.token == token else { return }
            oldestFirst.removeAll { $0 == id }
            if oldestFirst.count == 60 { cached.removeValue(forKey: oldestFirst.removeFirst()) }
            cached[id] = Cached(revision: revision, content: preview)
            oldestFirst.append(id)
        }
        lanes[nextLane] = task
        nextLane = (nextLane + 1) % lanes.count
        inFlight[id] = Load(revision: revision, token: token, task: task)
        await task.value
    }

    func cancelLoads() {
        for load in inFlight.values { load.task.cancel() }
        inFlight.removeAll()
        lanes = [nil, nil, nil]
        nextLane = 0
    }

    func invalidateFiles() {
        cancelLoads(for: .file)
        oldestFirst.removeAll { cached[$0]?.revision.kind == .file }
        cached = cached.filter { $0.value.revision.kind != .file }
        fileGeneration &+= 1
    }

    func retryLinks() {
        cancelLoads(for: .link)
        oldestFirst.removeAll { id in
            guard case .link(let link) = cached[id]?.content, link.image == nil, link.icon == nil else { return false }
            cached[id] = nil
            return true
        }
        linkGeneration &+= 1
    }

    private func cancelLoads(for kind: LibraryEntry.Kind) {
        for (id, load) in inFlight where load.revision.kind == kind {
            load.task.cancel()
            inFlight[id] = nil
        }
    }

    func clear() {
        cancelLoads()
        cached.removeAll()
        oldestFirst.removeAll()
    }

    private static func read(_ item: LibraryEntry, source: LibraryPreviewSource,
                             library: LibraryModel) async throws -> LibraryCardContent? {
        if case .link(let url) = source {
            guard let link = try await LibraryLinkThumbnail().load(url) else { return nil }
            return .link(link)
        }
        let text: String
        var artifact: Artifact?
        if item.kind == .artifact {
            guard let found = try await library.artifact(item) else { return nil }
            artifact = found
            text = found.latest.content
            guard text.utf8.count <= source.maxBytes else { return nil }
        } else {
            guard let data = try await library.previewFile(item, maxBytes: source.maxBytes) else { return nil }
            try Task.checkCancellation()
            if source == .pdf {
                guard let document = PDFDocument(data: data), let page = document.page(at: 0) else { return nil }
                let image = withExtendedLifetime(document) {
                    page.thumbnail(of: CGSize(width: 300, height: 380), for: .cropBox)
                }
                return .image(image, layout: .page)
            }
            guard let decoded = String(data: data, encoding: .utf8), !decoded.utf8.contains(0) else { return nil }
            text = decoded
        }
        try Task.checkCancellation()
        switch source {
        case .web(let svg):
            guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
            let document: String
            if let artifact {
                document = ArtifactTabView.document(for: artifact, content: text)
            } else {
                document = svg ? Self.svgDocument(text) : text
            }
            guard let image = try await LibraryWebThumbnail(transparent: svg).snapshot(document) else { return nil }
            return .image(image, layout: svg ? .diagram : .website)
        case .text(let separator):
            let delimiter = separator ?? (artifact?.detection.language == "csv" ? "," : artifact?.detection.language == "tsv" ? "\t" : nil)
            if let delimiter { return .table(text, separator: delimiter) }
            let lines = LibraryPreviewSource.excerpt(text)
            return lines.isEmpty ? nil : .text(lines)
        case .pdf, .link:
            return nil
        }
    }

    private static func svgDocument(_ content: String) -> String {
        "<!doctype html><html><head><meta name=\"viewport\" content=\"width=device-width\"><style>html,body{margin:0;height:100%;display:flex;align-items:center;justify-content:center;background:transparent}svg{max-width:100%;max-height:100%}</style></head><body>\(content)</body></html>"
    }
}

private final class LibraryWebThumbnail: NSObject, WKNavigationDelegate {
    private static let origin = URL(string: "https://artifact.hermes.invalid/")!
    private static let policy = "default-src 'none'; img-src data: blob:; media-src data: blob:; style-src 'unsafe-inline' data:; script-src 'none'; font-src data:; frame-src 'none'; form-action 'none'; base-uri 'none'"
    /// Serialize WebKit thumbnail snapshots so cold start on iPhone doesn't spawn parallel WebContent processes.
    private static var queue: Task<Void, Never>?
    private let webView: WKWebView
    private var navigation: WKNavigation?
    private var expectsLoad = false
    private var completion: CheckedContinuation<Bool, Never>?
    #if os(iOS)
    private var hostView: UIView?
    #endif

    init(transparent: Bool = false) {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        configuration.defaultWebpagePreferences.allowsContentJavaScript = false
        webView = WKWebView(frame: CGRect(x: 0, y: 0, width: 480, height: 320), configuration: configuration)
        super.init()
        webView.navigationDelegate = self
        if transparent {
            #if os(macOS)
            webView.setValue(false, forKey: "drawsBackground")
            #else
            webView.isOpaque = false
            webView.backgroundColor = .clear
            webView.scrollView.backgroundColor = .clear
            #endif
        }
    }

    func snapshot(_ html: String) async throws -> PlatformImage? {
        try Task.checkCancellation()
        let previous = Self.queue
        var result: PlatformImage?
        let work = Task {
            await previous?.value
            guard !Task.isCancelled else { return }
            result = try? await render(html)
        }
        Self.queue = work
        await withTaskCancellationHandler {
            await work.value
        } onCancel: {
            work.cancel()
        }
        try Task.checkCancellation()
        return result
    }

    private func render(_ html: String) async throws -> PlatformImage? {
        try Task.checkCancellation()
        var document = html
        if document.range(of: "name=\"viewport\"", options: .caseInsensitive) == nil {
            let viewport = "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            if let head = document.range(of: "<head[^>]*>", options: [.regularExpression, .caseInsensitive]) {
                document.insert(contentsOf: viewport, at: head.upperBound)
            } else {
                document = viewport + document
            }
        }
        #if os(iOS)
        attachOffscreen()
        #endif
        let response = HTTPURLResponse(url: Self.origin, statusCode: 200, httpVersion: "HTTP/1.1",
                                       headerFields: ["Content-Type": "text/html; charset=utf-8",
                                                      "Content-Security-Policy": Self.policy])!
        let timeout = Task { [weak self] in
            do { try await Task.sleep(for: .seconds(10)) } catch { return }
            self?.finish(false)
        }
        defer {
            timeout.cancel()
            webView.stopLoading()
            #if os(iOS)
            detachOffscreen()
            #endif
        }
        let ready = await withTaskCancellationHandler {
            await withCheckedContinuation { continuation in
                guard !Task.isCancelled else { continuation.resume(returning: false); return }
                completion = continuation
                expectsLoad = true
                navigation = webView.loadSimulatedRequest(URLRequest(url: Self.origin), response: response,
                                                          responseData: Data(document.utf8))
                if navigation == nil { finish(false) }
            }
        } onCancel: {
            Task { @MainActor in self.finish(false) }
        }
        guard ready else { return nil }
        try await Task.sleep(for: .milliseconds(150))
        try Task.checkCancellation()
        let config = WKSnapshotConfiguration()
        config.rect = webView.bounds
        config.snapshotWidth = 384
        config.afterScreenUpdates = true
        return try await webView.takeSnapshot(configuration: config)
    }

    #if os(iOS)
    /// On iOS, WebKit's compositor only paints a WKWebView reliably when it is in a UIWindow hierarchy.
    private func attachOffscreen() {
        guard let window = Self.activeWindow() else { return }
        let host = UIView(frame: CGRect(origin: .zero, size: webView.frame.size))
        host.alpha = 0.01
        host.isUserInteractionEnabled = false
        host.accessibilityElementsHidden = true
        host.clipsToBounds = true
        host.addSubview(webView)
        window.insertSubview(host, at: 0)
        host.layoutIfNeeded()
        hostView = host
    }

    private func detachOffscreen() {
        webView.removeFromSuperview()
        hostView?.removeFromSuperview()
        hostView = nil
    }

    private static func activeWindow() -> UIWindow? {
        let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
        let active = scenes.first { $0.activationState == .foregroundActive } ?? scenes.first
        return active?.windows.first(where: \.isKeyWindow) ?? active?.windows.first
    }
    #endif

    private func finish(_ success: Bool) {
        webView.stopLoading()
        let continuation = completion
        completion = nil
        continuation?.resume(returning: success)
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
        if action.targetFrame?.isMainFrame == true, action.request.url == Self.origin, expectsLoad {
            expectsLoad = false
            return .allow
        }
        return .cancel
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        if navigation === self.navigation { finish(true) }
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: any Error) {
        if navigation === self.navigation { finish(false) }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: any Error) {
        if navigation === self.navigation { finish(false) }
    }
}

private final class LibraryLinkThumbnail {
    private static let imageLimit = 4 * 1024 * 1024
    private static let session: URLSession = {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = 8
        configuration.timeoutIntervalForResource = 8
        configuration.httpShouldSetCookies = false
        configuration.httpCookieStorage = nil
        configuration.urlCredentialStorage = nil
        configuration.urlCache = nil
        return URLSession(configuration: configuration, delegate: LibraryLinkRedirects(), delegateQueue: nil)
    }()

    private var provider: LPMetadataProvider?

    func load(_ url: URL) async throws -> LibraryCardContent.LinkPreview? {
        guard url.user == nil, url.password == nil else { return nil }
        try Task.checkCancellation()
        let metadata = try? await systemMetadata(for: url)
        try Task.checkCancellation()
        let title = metadata?.title?.trimmingCharacters(in: .whitespacesAndNewlines)
        var cleanTitle = title.flatMap { $0.isEmpty ? nil : VisibleText.of($0) }
        var image = await Self.loadImage(from: metadata?.imageProvider, maxPixelSize: 512)
        try Task.checkCancellation()
        var icon = await Self.loadImage(from: metadata?.iconProvider, maxPixelSize: 96)
        try Task.checkCancellation()

        if image == nil, icon == nil,
           let (data, pageURL) = try? await Self.download(url, limit: 128 * 1024, prefix: true) {
            let page = LibraryLinkMetadata(html: String(decoding: data, as: UTF8.self), pageURL: pageURL)
            cleanTitle = cleanTitle ?? page.title.map { VisibleText.of($0) }
            image = await Self.loadImage(at: page.imageURL, maxPixelSize: 512)
            try Task.checkCancellation()
            icon = await Self.loadImage(at: page.iconURL, maxPixelSize: 96)
        }
        try Task.checkCancellation()
        guard image != nil || icon != nil || cleanTitle != nil else { return nil }
        return LibraryCardContent.LinkPreview(title: cleanTitle, image: image, icon: icon)
    }

    private func systemMetadata(for url: URL) async throws -> LPLinkMetadata {
        let provider = LPMetadataProvider()
        provider.timeout = 8
        provider.shouldFetchSubresources = true
        self.provider = provider
        defer { self.provider = nil }
        return try await withTaskCancellationHandler {
            try await provider.startFetchingMetadata(for: url)
        } onCancel: {
            Task { @MainActor in self.cancel() }
        }
    }

    private func cancel() {
        provider?.cancel()
        provider = nil
    }

    private static func loadImage(from provider: NSItemProvider?, maxPixelSize: Int) async -> PlatformImage? {
        guard let provider, !Task.isCancelled else { return nil }
        if provider.hasItemConformingToTypeIdentifier(UTType.image.identifier) {
            let data: Data? = await withCheckedContinuation { continuation in
                provider.loadDataRepresentation(forTypeIdentifier: UTType.image.identifier) { data, _ in
                    continuation.resume(returning: data)
                }
            }
            if let data {
                guard data.count <= imageLimit else { return nil }
                return thumbnail(data, maxPixelSize: maxPixelSize)
            }
        }
        let imageClass: any NSItemProviderReading.Type = PlatformImage.self
        guard !Task.isCancelled, provider.canLoadObject(ofClass: imageClass) else { return nil }
        let data: Data? = await withCheckedContinuation { continuation in
            _ = provider.loadObject(ofClass: imageClass) { object, _ in
                let image = object as? PlatformImage
                #if os(macOS)
                continuation.resume(returning: image?.tiffRepresentation)
                #else
                continuation.resume(returning: image?.pngData())
                #endif
            }
        }
        return data.flatMap { thumbnail($0, maxPixelSize: maxPixelSize) }
    }

    private static func loadImage(at url: URL?, maxPixelSize: Int) async -> PlatformImage? {
        guard let url, !Task.isCancelled, let (data, _) = try? await download(url, limit: imageLimit) else { return nil }
        return thumbnail(data, maxPixelSize: maxPixelSize)
    }

    private static func download(_ url: URL, limit: Int, prefix: Bool = false) async throws -> (Data, URL)? {
        guard WebLink.isWeb(url), url.user == nil, url.password == nil else { return nil }
        let (bytes, response) = try await session.bytes(for: URLRequest(url: url))
        defer { bytes.task.cancel() }
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode),
              let finalURL = http.url, prefix || http.expectedContentLength <= limit else { return nil }
        var data = Data()
        for try await byte in bytes {
            guard data.count < limit else { return nil }
            data.append(byte)
            if prefix, data.count == limit { break }
        }
        return data.isEmpty ? nil : (data, finalURL)
    }

    private static func thumbnail(_ data: Data, maxPixelSize: Int) -> PlatformImage? {
        let sourceOptions: [CFString: Any] = [kCGImageSourceShouldCache: false]
        guard let source = CGImageSourceCreateWithData(data as CFData, sourceOptions as CFDictionary) else { return nil }
        let thumbnailOptions: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceShouldCacheImmediately: true,
            kCGImageSourceThumbnailMaxPixelSize: maxPixelSize,
        ]
        guard let thumbnail = CGImageSourceCreateThumbnailAtIndex(source, 0, thumbnailOptions as CFDictionary) else { return nil }
        #if os(macOS)
        return NSImage(cgImage: thumbnail, size: NSSize(width: thumbnail.width, height: thumbnail.height))
        #else
        return UIImage(cgImage: thumbnail)
        #endif
    }
}

private final class LibraryLinkRedirects: NSObject, URLSessionTaskDelegate {
    nonisolated func urlSession(
        _ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest, completionHandler: @escaping @Sendable (URLRequest?) -> Void
    ) {
        guard let from = task.originalRequest?.url, let to = request.url,
              WebLink.isWeb(to), to.user == nil, to.password == nil,
              SameOriginRedirects.allows(from: from, to: to) else {
            completionHandler(nil)
            return
        }
        completionHandler(request)
    }
}

private struct LibraryGridCard: View {
    let workspace: BotWorkspace
    let library: LibraryModel
    let item: LibraryEntry
    let action: () -> Void

    @Environment(\.dynamicTypeSize) private var typeSize
    @Environment(\.colorSchemeContrast) private var contrast

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: Theme.Radius.card)
        Button(action: action) {
            VStack(alignment: .leading, spacing: 0) {
                LibraryPreviewCanvas(item: item, preview: library.previews.content(for: item))
                VStack(alignment: .leading, spacing: 4) {
                    if typeSize.isAccessibilitySize {
                        title
                    } else {
                        title.lineLimit(2, reservesSpace: true)
                    }
                    Text(metadata)
                        .font(.caption)
                        .foregroundStyle(Theme.secondaryText)
                        .lineLimit(1)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(10)
            }
            .background(Theme.surface)
            .clipShape(shape)
            .overlay {
                shape.strokeBorder(contrast == .increased ? Theme.secondaryText : Theme.hairline)
            }
            .contentShape(shape)
        }
        .buttonStyle(.plain)
        .accessibilityLabel(LibraryLine.itemLabel(item, workspace: workspace))
        .accessibilityHint(LibraryLine.openHint(item))
        .accessibilityIdentifier("library.item.\(item.kind.rawValue)")
        .modifier(LibraryPreviewLoading(workspace: workspace, library: library, item: item))
    }

    private var title: some View {
        Text(VisibleText.of(item.title))
            .font(.subheadline.weight(.semibold))
            .foregroundStyle(Theme.primaryText)
    }

    private var metadata: String {
        let source = item.kind == .link && !item.format.isEmpty
            ? VisibleText.of(item.format) : LibraryLine.place(item, workspace: workspace)
        return [item.at.map { LibraryFormat.stamp($0) }, source].compactMap { $0 }.joined(separator: " · ")
    }
}

private struct LibraryPreviewLoading: ViewModifier {
    let workspace: BotWorkspace
    let library: LibraryModel
    let item: LibraryEntry
    var imagesOnly = false

    func body(content: Content) -> some View {
        let request = switch item.kind {
        case .link:
            PreviewRequest(item: item, online: true, generation: library.previews.linkGeneration)
        case .file:
            PreviewRequest(item: item, online: workspace.roster?.isConnected == true, generation: library.previews.fileGeneration)
        default:
            PreviewRequest(item: item, online: workspace.connection.isOnline || workspace.roster?.isConnected == true, generation: 0)
        }
        content.task(id: request) {
            if imagesOnly, case .text? = LibraryPreviewSource(item: item) { return }
            await library.previews.load(item, library: library)
        }
    }

    private struct PreviewRequest: Equatable {
        let item: LibraryEntry
        let online: Bool
        let generation: Int
    }
}

private struct LibraryPreviewCanvas: View {
    let item: LibraryEntry
    let preview: LibraryCardContent?
    private var style: LibraryPreviewStyle { LibraryPreviewStyle(item) }

    var body: some View {
        style.tint.opacity(0.13)
            .frame(height: 112)
            .overlay {
                if let preview {
                    content(preview)
                } else {
                    illustration
                }
            }
            .overlay(alignment: .topLeading) {
                badge.padding(8)
            }
            .overlay(alignment: .topTrailing) {
                if item.kind == .artifact, item.versions > 1 {
                    pill(String(localized: "v\(item.versions)")).padding(8)
                }
            }
            .overlay(alignment: .bottomTrailing) {
                if item.kind == .file || item.kind == .artifact, !item.format.isEmpty {
                    let format = item.kind == .file ? item.format.uppercased() : LibraryFormat.name(item.format)
                    pill(VisibleText.of(format)).padding(8)
                }
            }
            .clipped()
            .accessibilityHidden(true)
    }

    @ViewBuilder
    private func content(_ preview: LibraryCardContent) -> some View {
        switch preview {
        case .image(let image, let layout):
            GeometryReader { geometry in
                let picture = Image(platformImage: image).resizable()
                switch layout {
                case .page:
                    picture.scaledToFit()
                        .frame(width: min(150, geometry.size.width))
                        .frame(width: geometry.size.width, height: geometry.size.height, alignment: .top)
                        .padding(.top, 6)
                case .diagram:
                    picture.scaledToFit()
                        .frame(width: geometry.size.width, height: geometry.size.height)
                case .website:
                    picture.scaledToFill()
                        .frame(width: geometry.size.width, height: geometry.size.height, alignment: .top)
                }
            }
        case .text(let lines):
            textCanvas(monospaced: item.kind == .artifact && item.format != "markdown"
                       || LibraryFileCategory.category(for: item.format) == .code) {
                ForEach(lines.indices, id: \.self) { row in
                    Text(verbatim: lines[row].isEmpty ? " " : lines[row])
                }
            }
        case .table(let text, let separator):
            let rows = LibraryPreviewSource.tableRows(text, separator: separator)
            let columns = rows.map(\.count).max() ?? 0
            if rows.isEmpty {
                illustration
            } else {
                textCanvas(monospaced: true) {
                    ForEach(rows.indices, id: \.self) { row in
                        HStack(spacing: 2) {
                            ForEach(0..<columns, id: \.self) { column in
                                let cell = column < rows[row].count ? rows[row][column] : ""
                                Text(verbatim: cell.isEmpty ? " " : cell)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .background(style.tint.opacity(row == 0 ? 0.20 : 0.07))
                            }
                        }
                    }
                }
            }
        case .link(let link):
            if let image = link.image {
                GeometryReader { geometry in
                    Image(platformImage: image)
                        .resizable()
                        .scaledToFill()
                        .frame(width: geometry.size.width, height: geometry.size.height, alignment: .center)
                }
            } else {
                VStack(alignment: .leading, spacing: 3) {
                    if let title = link.title {
                        Text(title)
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(Theme.primaryText)
                            .lineLimit(2)
                    }
                    Text(item.format.isEmpty ? String(localized: "Link") : VisibleText.of(item.format))
                        .font(.caption2.weight(.medium))
                        .foregroundStyle(Theme.secondaryText)
                        .lineLimit(1)
                    if let url = URL(string: item.ref), WebLink.isWeb(url), !url.path().isEmpty, url.path() != "/" {
                        Text(VisibleText.of(url.path()))
                            .font(.caption2.monospaced())
                            .foregroundStyle(Theme.secondaryText)
                            .lineLimit(1)
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .bottomLeading)
                .padding(.horizontal, 10)
                .padding(.bottom, 10)
                .padding(.top, 38)
            }
        }
    }

    @ViewBuilder
    private var badge: some View {
        if case .link(let link) = preview, let icon = link.icon {
            Image(platformImage: icon)
                .resizable()
                .scaledToFill()
                .frame(width: 28, height: 28)
                .clipShape(RoundedRectangle(cornerRadius: 8))
                .overlay {
                    RoundedRectangle(cornerRadius: 8).strokeBorder(.white.opacity(0.18))
                }
        } else {
            Image(systemName: style.symbol)
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(.white)
                .frame(width: 28, height: 28)
                .background(Color(white: 0.16), in: RoundedRectangle(cornerRadius: 8))
        }
    }

    private func textCanvas<Rows: View>(monospaced: Bool, @ViewBuilder rows: () -> Rows) -> some View {
        VStack(alignment: .leading, spacing: 0, content: rows)
            .font(.system(size: 6.5, design: monospaced ? .monospaced : .default))
            .foregroundStyle(Theme.primaryText)
            .lineLimit(1)
            .padding(6)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .background(Theme.surface, in: RoundedRectangle(cornerRadius: 5))
            .padding(.leading, 42)
            .padding(.trailing, 8)
            .padding(.vertical, 6)
    }

    @ViewBuilder
    private var illustration: some View {
        switch style {
        case .document, .markdown:
            VStack(alignment: .leading, spacing: 6) {
                mark(28, opacity: 0.65)
                mark(50)
                mark(50)
                mark(39)
            }
            .padding(9)
            .background(Theme.surface, in: RoundedRectangle(cornerRadius: 6))
        case .code:
            VStack(alignment: .leading, spacing: 5) {
                mark(32, opacity: 0.65)
                mark(50).padding(.leading, 9)
                mark(38).padding(.leading, 9)
                mark(18, opacity: 0.65)
            }
            .frame(width: 76, height: 52, alignment: .leading)
            .padding(.leading, 10)
            .background(style.tint.opacity(0.16), in: RoundedRectangle(cornerRadius: 6))
        case .table:
            VStack(spacing: 2) {
                ForEach(0..<4) { row in
                    HStack(spacing: 2) {
                        ForEach(0..<3) { _ in
                            RoundedRectangle(cornerRadius: 2)
                                .fill(style.tint.opacity(row == 0 ? 0.65 : 0.25))
                                .frame(width: 20, height: 8)
                        }
                    }
                }
            }
            .padding(6)
            .background(Theme.surface, in: RoundedRectangle(cornerRadius: 6))
        case .web:
            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 3) {
                    ForEach(0..<3) { _ in
                        Circle().fill(style.tint.opacity(0.6)).frame(width: 4, height: 4)
                    }
                }
                RoundedRectangle(cornerRadius: 3)
                    .fill(style.tint.opacity(0.25))
                    .frame(width: 70, height: 21)
                mark(44)
            }
            .padding(6)
            .background(Theme.surface, in: RoundedRectangle(cornerRadius: 6))
        case .archive, .generic:
            Image(systemName: style.symbol)
                .font(.system(size: 32, weight: .light))
                .foregroundStyle(style.tint)
        case .link(let host):
            VStack(alignment: .leading, spacing: 4) {
                Text(host.isEmpty ? String(localized: "Link") : VisibleText.of(host))
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(Theme.primaryText)
                if let url = URL(string: item.ref), WebLink.isWeb(url), !url.path().isEmpty {
                    Text(VisibleText.of(url.path()))
                        .font(.caption.monospaced())
                        .foregroundStyle(Theme.secondaryText)
                }
            }
            .lineLimit(1)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 10)
            .padding(.top, 24)
        }
    }

    private func mark(_ width: CGFloat, opacity: Double = 0.3) -> some View {
        Capsule().fill(style.tint.opacity(opacity)).frame(width: width, height: 4)
    }

    private func pill(_ title: String) -> some View {
        Text(title)
            .font(.system(size: 9, weight: .semibold))
            .foregroundStyle(Theme.primaryText)
            .lineLimit(1)
            .padding(.horizontal, 6)
            .padding(.vertical, 3)
            .background(Theme.surface, in: Capsule())
    }
}

private struct LibraryRowThumbnail: View {
    let item: LibraryEntry
    let preview: LibraryCardContent?

    var body: some View {
        let style = LibraryPreviewStyle(item)
        Group {
            if let picture {
                Image(platformImage: picture)
                    .resizable()
                    .scaledToFill()
            } else {
                VStack(spacing: 2) {
                    Image(systemName: style.symbol)
                        .font(.system(size: 14, weight: .semibold))
                    if item.kind == .file, !item.format.isEmpty {
                        Text(VisibleText.of(item.format.uppercased()))
                            .font(.system(size: 7, weight: .semibold))
                            .lineLimit(1)
                            .padding(.horizontal, 2)
                    }
                }
                .foregroundStyle(Theme.primaryText)
            }
        }
        .frame(width: 40, height: 40)
        .background(style.tint.opacity(0.15))
        .clipShape(RoundedRectangle(cornerRadius: 9))
        .accessibilityHidden(true)
    }

    private var picture: PlatformImage? {
        switch preview {
        case .image(let image, _): image
        case .link(let link): link.icon ?? link.image
        default: nil
        }
    }
}

/// A picture or video. A picture with a full gateway path shows itself, read through the gateway
/// into memory only; anything else shows its glyph, and a picture on the web loads only in its chat.
struct LibraryMediaTile: View {
    let workspace: BotWorkspace
    let item: LibraryEntry
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Color.clear
                .aspectRatio(1, contentMode: .fit)
                .overlay {
                    if item.kind == .picture, item.isAbsolutePath, workspace.roster != nil {
                        GatewayFileImage(source: .path(item.ref)) { phase in
                            switch phase {
                            case .success(let image):
                                image.resizable().scaledToFill()
                            default:
                                glyph
                            }
                        }
                    } else {
                        glyph
                    }
                }
                .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                .overlay(alignment: .bottomLeading) {
                    if item.kind == .video {
                        Image(systemName: "play.fill")
                            .font(.caption.weight(.bold))
                            .foregroundStyle(.white)
                            .padding(6)
                            .background(Circle().fill(.black.opacity(0.45)))
                            .padding(6)
                            .accessibilityHidden(true)
                    }
                }
                .contentShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(LibraryLine.kindName(item)), \(VisibleText.of(item.title)), \(LibraryLine.place(item, workspace: workspace))")
        .accessibilityHint(String(localized: "Opens it in its chat."))
        .accessibilityIdentifier("library.item.\(item.kind.rawValue)")
    }

    private var glyph: some View {
        ZStack {
            Theme.controlFill
            VStack(spacing: 4) {
                Image(systemName: item.isWeb ? "globe" : LibraryLine.symbol(item))
                    .font(.system(size: 20))
                    .foregroundStyle(Theme.secondaryText)
                Text(VisibleText.of(item.title))
                    .font(.caption2)
                    .foregroundStyle(Theme.secondaryText)
                    .lineLimit(2)
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, 6)
            }
        }
    }
}

// MARK: Search

/// Library's search results (`docs/neo-library.md` §3): today's search filters and the kinds,
/// then Chats, Artifacts, Media and Files. The chat list shows the same results while its composer
/// searches, and hands them to Library on a tap.
struct LibraryResults: View {
    let workspace: BotWorkspace
    let library: LibraryModel
    let search: ChatSearch
    let query: String
    @Binding var scope: LibraryScope
    /// Library's own search, or the chat list's (which keeps its filters, and ignores Library's
    /// Bot and chat menus).
    var place: LibraryScope.Place = .search
    let open: (LibraryPick) -> Void

    private var found: [LibraryEntry] {
        LibraryQuery.matches(query, in: place == .chatList ? library.allItems : library.items)
    }

    /// Search's order: Chats, then Artifacts, Files, Media and Links, as its pills.
    private static let order: [LibrarySection] = [.artifacts, .files, .media, .links]

    var body: some View {
        let found = found
        let counts = LibraryQuery.counts(found)
        let chatCount = search.hits.count + search.projects.count
        LibraryScopeChips(scope: $scope, workspace: workspace, place: place, counts: counts, chatCount: search.isLoading ? nil : chatCount)
            .modifier(SidebarRowInsets())
            .onAppear { search.filter = LibraryModel.chatFilter(scope) }
            .onChange(of: scope) { search.filter = LibraryModel.chatFilter(scope) }
        if scope.shows(.chats) {
            chats
        }
        ForEach(Self.order, id: \.self) { section in
            let items = LibraryQuery.section(section, in: found)
            if scope.shows(section), !items.isEmpty {
                LibrarySectionHeader(section: section, count: items.count, showsSeeAll: scope == .all) {
                    scope = LibraryScope(rawValue: section.rawValue) ?? .all
                }
                LibrarySectionItems(workspace: workspace, library: library, section: section,
                             items: scope == .all ? Array(items.prefix(LibraryQuery.browseLimit(section))) : items,
                             layout: .list) { open(.item($0)) }
            }
        }
        if isEmpty(found) {
            VStack(spacing: 8) {
                Image(systemName: "magnifyingglass")
                    .font(.system(size: 26))
                    .foregroundStyle(Theme.secondaryText)
                    .accessibilityHidden(true)
                Text("Nothing matches “\(query.trimmingCharacters(in: .whitespacesAndNewlines))”")
                    .font(.headline)
                    .multilineTextAlignment(.center)
                if scope != .all {
                    Button("Search All") { scope = .all }
                        .font(.subheadline.weight(.semibold))
                        .cardButton()
                }
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 24)
            .modifier(SidebarRowInsets())
            .accessibilityIdentifier("library.noResults")
        }
    }

    private func isEmpty(_ found: [LibraryEntry]) -> Bool {
        guard !search.isLoading, !search.shownQuery.isEmpty || !search.isActive else { return false }
        let chats = scope.shows(.chats) && !(search.hits.isEmpty && search.projects.isEmpty)
        let items = found.contains { scope.shows($0.section) }
        return !chats && !items && search.failure == nil
    }

    @ViewBuilder
    private var chats: some View {
        if search.isLoading || !search.hits.isEmpty || !search.projects.isEmpty || search.failure != nil {
            HStack {
                Text(LibrarySection.chats.title)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(Theme.secondaryText)
                    .accessibilityAddTraits(.isHeader)
                Spacer()
            }
            .padding(.top, 10)
            .frame(minHeight: 32)
            .modifier(SidebarRowInsets())
        }
        if let line = statusLine {
            Group {
                if search.isLoading {
                    ShimmerText(text: line, font: .footnote.weight(.medium), tone: .row)
                } else {
                    Text(line)
                        .font(.footnote.weight(.medium))
                        .foregroundStyle(search.reach == .fullText || search.reach == .titlesFirst ? Theme.secondaryText : Theme.warning)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.bottom, 4)
            .modifier(SidebarRowInsets())
            .accessibilityAddTraits(.updatesFrequently)
        }
        Group {
            ForEach(search.projects) { project in
                SidebarRow(isSelected: false, height: 44) {
                    open(.project(project.id))
                } label: {
                    HStack(spacing: 10) {
                        ProjectTile(appearance: ProjectAppearance(color: project.color, icon: project.icon), size: 22)
                        Text(project.name).font(.subheadline.weight(.semibold))
                    }
                }
                .accessibilityLabel(Text("Project \(project.name)"))
            }
            ForEach(search.hits) { hit in
                SearchResultRow(hit: hit, time: search.time(of: hit), place: search.place(of: hit)) {
                    open(.hit(hit))
                }
                .accessibilityIdentifier("library.chatHit")
            }
        }
        .opacity(search.isLoading && search.showsEarlierQuery ? 0.5 : 1)
    }

    /// Today's search line (`SearchResultsSection`), shimmering while the gateway searches.
    private var statusLine: String? {
        if search.isLoading, search.hits.isEmpty { return String(localized: "Searching what was said") }
        switch search.reach {
        case .savedTitles: return String(localized: "Showing saved chats only. Connect to search everything.")
        case .titlesOnly:
            switch workspace.setup.facts.botMode {
            case .stopped(let problem) where SetupFix(problem)?.action == .signIn:
                return String(localized: "Searching titles only. Sign in to Bot Mode to search what was said.")
            case .connecting, .stopped: return String(localized: "Searching titles only until Bot Mode answers.")
            case .notLinked, .online: return String(localized: "Searching titles only. Bot Mode searches what was said.")
            }
        case .titlesFirst: return String(localized: "Titles that match · searching what was said")
        case .fullText: return search.failure ?? search.countLine
        }
    }
}

/// The pills (`docs/neo-library.md` §1): browse's kinds, or search's Chats and kinds with their
/// counts, or the chat list's filters before the kinds. The one on is filled with ink.
struct LibraryScopeChips: View {
    @Binding var scope: LibraryScope
    let workspace: BotWorkspace
    var place: LibraryScope.Place = .search
    let counts: [LibrarySection: Int]
    /// Chats found, once the search has answered.
    let chatCount: Int?

    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                ForEach(options, id: \.self) { option in
                    let selected = scope == option
                    let count = count(for: option)
                    Button {
                        scope = option
                    } label: {
                        HStack(spacing: 4) {
                            Text(option.title)
                            if let count, count > 0 {
                                Text("\(count)").monospacedDigit().opacity(0.6)
                            }
                        }
                        .font(.subheadline.weight(selected ? .semibold : .medium))
                        .foregroundStyle(selected ? Theme.inkForeground : Theme.primaryText)
                        .padding(.horizontal, 14)
                        .frame(height: 34)
                        .background(selected ? Theme.ink : Theme.controlFill, in: Capsule())
                        .frame(minHeight: 44)
                        .contentShape(Capsule())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(option.title)
                    .accessibilityValue(count.map { String(localized: "\($0) found") } ?? "")
                    .accessibilityAddTraits(selected ? .isSelected : [])
                    .accessibilityIdentifier("library.scope.\(option.rawValue)")
                }
            }
        }
        .scrollClipDisabled()
    }

    /// The place's pills; one handed over from the chat list that Library's search doesn't offer
    /// stays on the end while it's on.
    private var options: [LibraryScope] {
        let offered = LibraryScope.offered(place, hasProjects: workspace.projects.isAvailable, hasBotMode: workspace.roster != nil)
        return offered.contains(scope) || place == .browse ? offered : offered + [scope]
    }

    private func count(for option: LibraryScope) -> Int? {
        switch option {
        case .chats: chatCount
        case .artifacts: counts[.artifacts]
        case .media: counts[.media]
        case .files: counts[.files]
        case .links: counts[.links]
        case .all, .projects, .bots, .routines: nil
        }
    }
}

// MARK: Pages

/// See all: every item of a section, with file-type and site filters.
struct LibrarySectionPage: View {
    let workspace: BotWorkspace
    let library: LibraryModel
    let section: LibrarySection
    let open: (LibraryEntry) -> Void
    @State private var fileCategory: LibraryFileCategory?
    @State private var linkHost: String?

    var body: some View {
        @Bindable var library = library
        let items = LibraryQuery.section(section, in: library.items)
        List {
            if items.isEmpty {
                LibraryEmptyNote().modifier(SidebarRowInsets())
            } else {
                switch section {
                case .files: files(items)
                case .links: links(items)
                default: sectionItems(items)
                }
            }
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .background(Theme.canvas)
        .environment(\.references, ReferenceContext(workspace: workspace))
        .navigationTitle(section.title)
        .toolbar {
            if section != .media {
                ToolbarItem {
                    LibraryLayoutToggle(layout: $library.layout)
                }
            }
        }
        .accessibilityIdentifier("library.section.\(section.rawValue)")
        .onDisappear { library.previews.cancelLoads() }
    }

    @ViewBuilder
    private func files(_ items: [LibraryEntry]) -> some View {
        let categories = LibraryQuery.fileCategories(in: items)
        let selected = fileCategory.flatMap { categories.contains($0) ? $0 : nil }
        let groups = Dictionary(grouping: items) { LibraryFileCategory.category(for: $0.format) }
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                chip(String(localized: "All"), count: items.count, selected: selected == nil) { fileCategory = nil }
                ForEach(categories, id: \.self) { category in
                    chip(category.title, count: groups[category]?.count ?? 0, selected: selected == category) {
                        fileCategory = category
                    }
                }
            }
        }
        .modifier(SidebarRowInsets())
        if selected == nil, library.layout == .grid, categories.count > 1 {
            ForEach(categories, id: \.self) { category in
                if let files = groups[category] {
                    HStack(spacing: 6) {
                        Label(category.title, systemImage: category.symbol)
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(Theme.primaryText)
                        Text("\(files.count)")
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(Theme.secondaryText)
                    }
                    .padding(.top, 6)
                    .accessibilityElement(children: .combine)
                    .accessibilityAddTraits(.isHeader)
                    .modifier(SidebarRowInsets())
                    sectionItems(files)
                }
            }
        } else {
            sectionItems(LibraryQuery.files(in: selected, from: items))
        }
    }

    private func links(_ items: [LibraryEntry]) -> some View {
        let hosts = LibraryQuery.linkHosts(in: items)
        let selected = linkHost.flatMap { hosts.contains($0) ? $0 : nil }
        let counts = items.reduce(into: [String: Int]()) { $0[$1.format, default: 0] += 1 }
        return Group {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    chip(String(localized: "All"), count: items.count, selected: selected == nil) { linkHost = nil }
                    ForEach(hosts, id: \.self) { host in
                        chip(VisibleText.of(host), count: counts[host, default: 0], selected: selected == host) {
                            linkHost = host
                        }
                    }
                }
            }
            .modifier(SidebarRowInsets())
            sectionItems(LibraryQuery.links(forHost: selected, from: items))
        }
    }

    private func sectionItems(_ items: [LibraryEntry]) -> some View {
        LibrarySectionItems(workspace: workspace, library: library, section: section, items: items, layout: library.layout, open: open)
    }

    private func chip(_ title: String, count: Int, selected: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 4) {
                Text(title)
                Text("\(count)").monospacedDigit().opacity(0.6)
            }
            .font(.subheadline.weight(selected ? .semibold : .medium))
            .foregroundStyle(selected ? Theme.inkForeground : Theme.primaryText)
            .padding(.horizontal, 14)
            .padding(.vertical, 8)
            .background(selected ? Theme.ink : Theme.controlFill, in: Capsule())
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(title)
        .accessibilityValue(Text("\(count) found"))
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}

/// An artifact on its own, its newest version read from its chat (`docs/neo-library.md` §3): HTML
/// and SVG in the same sandbox as the Inspector's (its policy as a response header, no network),
/// code as text. Open chat goes to the chat it is in.
struct LibraryArtifactPage: View {
    let workspace: BotWorkspace
    let library: LibraryModel
    let item: LibraryEntry

    @Environment(\.libraryNavigation) private var navigation
    @State private var state = Loading.loading

    enum Loading {
        case loading
        case shown(Artifact)
        case gone
        case failed
    }

    var body: some View {
        Group {
            switch state {
            case .loading:
                VStack(alignment: .leading, spacing: 12) {
                    ShimmerText(text: String(localized: "Opening the artifact"), tone: .row)
                    SkeletonRows(count: 3)
                }
                .padding(20)
                .frame(maxHeight: .infinity, alignment: .top)
            case .shown(let artifact):
                let content = artifact.latest.content
                if artifact.detection.kind == .code {
                    CodeTextView(text: .constant(content), language: artifact.detection.language)
                } else {
                    SandboxedArtifactView(html: ArtifactTabView.document(for: artifact, content: content), allowsNetwork: false)
                        .background(Theme.surface)
                        .accessibilityIdentifier("library.artifact.page")
                }
            case .gone:
                StateMessage(symbol: "sparkles", title: String(localized: "This artifact isn't in the chat anymore"),
                             message: String(localized: "It may be further back than Library reads, or the reply was removed."),
                             actionTitle: String(localized: "Open chat")) { openChat() }
            case .failed:
                StateMessage(symbol: "exclamationmark.triangle", title: String(localized: "Couldn't read the chat"),
                             message: String(localized: "Check the gateway is reachable, then try again."),
                             actionTitle: String(localized: "Try again")) { Task { await load() } }
            }
        }
        .background(Theme.canvas)
        .navigationTitle(VisibleText.of(item.title))
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button("Open chat", systemImage: "bubble.left") { openChat() }
                    .accessibilityIdentifier("library.artifact.openChat")
            }
        }
        .task(id: item.id) { await load() }
    }

    private func load() async {
        state = .loading
        do {
            state = try await library.artifact(item).map(Loading.shown) ?? .gone
        } catch is CancellationError {
            return
        } catch {
            state = .failed
        }
    }

    private func openChat() {
        navigation?.expectChatOverLibrary()
        library.openChat(item)
    }
}
