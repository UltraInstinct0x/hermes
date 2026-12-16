import HermesKit
import HermesPush
import SwiftUI

/// Tasks (`docs/neo-tasks.md`): each Bot's run log for this window's gateway, filtered to one Bot from
/// the title (iPhone) or the toolbar (iPad, Mac). The next wake, then Now, Today and Yesterday. A
/// row opens its run's detail in place.
struct TaskFeedScreen: View {
    let workspace: BotWorkspace
    var showsBack = false

    @Environment(AppModel.self) private var app
    @Environment(WindowRouter.self) private var router: WindowRouter?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.calendar) private var calendar
    @Environment(\.horizontalSizeClass) private var horizontalSizeClass
    @Environment(\.openURL) private var openURL
    @State private var opened: String?
    @State private var showsRoutines = false
    @State private var query = ""

    private var model: TaskFeedModel { app.taskFeed(for: workspace) }

    var body: some View {
        let model = model
        #if os(macOS)
        Group {
            if let id = opened {
                TaskFeedDetailView(model: model, workspace: workspace, entryID: id) {
                    opened = nil
                }
            } else {
                feedView(model: model)
            }
        }
        .onAppear { model.start() }
        .onDisappear { model.stop() }
        .onChange(of: workspace.roster?.isConnected) { _, connected in
            if connected == true { Task { await model.refresh() } }
        }
        .navigationDestination(isPresented: $showsRoutines) {
            RoutineBoardScreen(workspace: workspace)
        }
        #else
        feedView(model: model)
            .onAppear { model.start() }
            .onDisappear { model.stop() }
            .onChange(of: workspace.roster?.isConnected) { _, connected in
                if connected == true { Task { await model.refresh() } }
            }
            .navigationDestination(item: $opened) { id in
                TaskFeedDetailView(model: model, workspace: workspace, entryID: id)
            }
            .navigationDestination(isPresented: $showsRoutines) {
                RoutineBoardScreen(workspace: workspace, showsBack: true)
            }
        #endif
    }

    private func feedView(model: TaskFeedModel) -> some View {
        let now = Date.now
        let searching = NeoSearchOrAsk.message(query) != nil
        let entries = model.entries(app: app, now: now, calendar: calendar).filter {
            NeoSearchOrAsk.matches(query, in: $0.title, $0.asked, $0.output, $0.bot,
                                   workspace.roster?.bot(named: $0.bot)?.title)
        }
        let sections = TaskFeedSections.sections(entries, now: now, calendar: calendar)
        return ScrollView {
            LazyVStack(alignment: .leading, spacing: 12) {
                if workspace.roster == nil {
                    unlinked
                } else {
                    // On iPhone Routines shares the nav's slot 2 with Tasks: its row heads Tasks, as
                    // the sidebar's row does on iPad and Mac (`docs/neo-interface.md`).
                    if horizontalSizeClass == .compact && !searching { routinesRow }
                    if !model.hasLoaded {
                        SkeletonRows(count: 4)
                    } else {
                        if !searching {
                            if let wake = model.nextWake { NextWakeCard(wake: wake, roster: workspace.roster) }
                            if !model.shownGaps.isEmpty { coverage(model) }
                        }
                        if sections.isEmpty {
                            if searching {
                                Text("No tasks match your search.").foregroundStyle(Theme.secondaryText)
                            } else {
                                empty
                            }
                        }
                        ForEach(sections, id: \.0) { item in
                            Text(title(item.0))
                                .font(.subheadline.weight(.semibold))
                                .foregroundStyle(Theme.secondaryText)
                                .padding(.top, 6)
                                .accessibilityAddTraits(.isHeader)
                            ForEach(item.1) { entry in
                                TaskFeedRow(entry: entry, roster: workspace.roster, now: now) {
                                    opened = entry.id
                                } openNeedsYou: {
                                    model.openNeedsYou()
                                } openChild: { child in
                                    openChild(child, of: entry, model: model)
                                }
                            }
                        }
                    }
                }
            }
            .animation(reduceMotion ? nil : Theme.cardMotion, value: entries.map(\.id))
            .frame(maxWidth: 660, alignment: .leading)
            .padding(20)
            .frame(maxWidth: .infinity)
            #if os(iOS)
            NeoHeaderTapSurface().frame(height: 44)
            #endif
        }
        #if os(iOS)
        .neoScreenHeader(id: "tasks.header", enabled: horizontalSizeClass == .compact, showsBack: showsBack) {
            if model.bots.count > 1 {
                NeoFilterTitle(title: String(localized: "Tasks"), active: chosenBotTitle(model),
                               label: String(localized: "Filter tasks")) { botFilter(model) }
            } else {
                Text("Tasks")
            }
        } actions: {
            EmptyView()
        }
        #endif
        .toolbar {
            if model.bots.count > 1, usesToolbarFilter {
                ToolbarItem(placement: .primaryAction) {
                    NeoFilterToolbarMenu(isFiltered: model.chosenBot != nil, label: String(localized: "Filter tasks"),
                                         identifier: "tasks.filter") { botFilter(model) }
                }
            }
        }
        .neoComposer(workspace: workspace, place: .tasks, query: $query)
        .background(Theme.canvas)
        .navigationTitle("Tasks")
        .neoPlaceScroll("tasks.\(workspace.id)")
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("tasks.feedContent")
        .refreshable { await model.refresh() }
    }

    private var routinesRow: some View {
        Button {
            showsRoutines = true
        } label: {
            HStack(spacing: 12) {
                Image(systemName: "calendar.badge.clock")
                    .font(.body)
                    .foregroundStyle(Theme.secondaryText)
                    .frame(width: 24)
                Text("Routines")
                    .font(.body)
                    .foregroundStyle(Theme.primaryText)
                Spacer(minLength: 8)
                Image(systemName: "chevron.right")
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(Theme.tertiaryText)
            }
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityHint(String(localized: "Every Bot's routines and the gateway's own."))
        .accessibilityIdentifier("tasks.routines")
    }

    /// iPad and Mac show no title to tap: the Bot filter is a toolbar button there.
    private var usesToolbarFilter: Bool {
        #if os(iOS)
        horizontalSizeClass != .compact
        #else
        true
        #endif
    }

    private func chosenBotTitle(_ model: TaskFeedModel) -> String? {
        guard let name = model.chosenBot else { return nil }
        return model.bots.first { $0.name == name }.map { VisibleText.of($0.title) } ?? name
    }

    /// Which Bot's runs show: All Bots, or one.
    private func botFilter(_ model: TaskFeedModel) -> some View {
        Picker("Bot", selection: Binding(get: { model.chosenBot }, set: { model.chosenBot = $0 })) {
            Text("All Bots").tag(String?.none)
            ForEach(model.bots) { bot in
                Text(VisibleText.of(bot.title)).tag(Optional(bot.name))
            }
        }
        .pickerStyle(.inline)
        .labelsHidden()
    }

    private var unlinked: some View {
        let status = GatewaySetup.needsBotMode(id: "tasks.\(workspace.id)", title: String(localized: "Tasks"), workspace.setup.facts)
        return SetupNote(status: status, actionTitle: status.fix?.title) {
            router?.sheet = .editGateway(workspace.bot)
        }
        .accessibilityIdentifier("tasks.unlinked")
    }

    private func coverage(_ model: TaskFeedModel) -> some View {
        let names = TaskFeedCoverage.phrases(model.shownGaps, single: model.chosenBot != nil) { bot in
            VisibleText.of(workspace.roster?.bot(named: bot)?.title ?? bot)
        }
        let status = SetupStatus.unknown(id: "tasks.coverage", title: String(localized: "Tasks"),
                                         reason: String(localized: "Couldn't check: \(names.joined(separator: ", ")). Rows from there may be missing."))
        return SetupNote(status: status, actionTitle: model.isChecking ? String(localized: "Checking…") : String(localized: "Check again")) {
            Task { await model.refresh() }
        }
        .disabled(model.isChecking)
        .accessibilityIdentifier("tasks.coverage")
    }

    private var empty: some View {
        VStack(alignment: .leading, spacing: 4) {
            Label("Nothing since yesterday", systemImage: "checklist")
                .font(.subheadline.weight(.medium))
            Text("When a Bot runs a routine, works on a card or sends a helper, it shows here. Chats stay in Chats.")
                .font(.subheadline)
                .foregroundStyle(Theme.secondaryText)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .surface(radius: Theme.Radius.card)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("tasks.empty")
    }

    private func title(_ section: TaskFeedSections.Section) -> LocalizedStringKey {
        switch section {
        case .now: "Now"
        case .today: "Today"
        case .yesterday: "Yesterday"
        }
    }

    private func openChild(_ child: TaskFeedEntry.Child, of entry: TaskFeedEntry, model: TaskFeedModel) {
        let profile = entry.profile ?? entry.bot
        switch child.kind {
        case .file(_, let path, _):
            if let session = entry.sessionID {
                model.openFile(path: path, sessionID: session, profile: profile, title: entry.title)
            } else {
                opened = entry.id
            }
        case .artifact:
            if let session = entry.sessionID {
                model.openChat(session, profile: profile, title: entry.title)
            } else {
                opened = entry.id
            }
        case .link(_, let raw):
            if let url = URL(string: raw), WebLink.isWeb(url) { openURL(url) }
        case .output, .skill:
            opened = entry.id
        case .helper(let sessionID, _):
            model.openChat(sessionID, profile: profile, title: child.title)
        case .card(let ref, _):
            model.openCard(ref)
        }
    }
}

/// When the shown Bots wake next (`docs/neo-tasks.md` §1), and the next follow-up: one a Bot set for
/// itself, else one set to run once.
private struct NextWakeCard: View {
    let wake: NextWake
    let roster: BotRoster?

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: wake.followUp != nil || wake.next.isSelfSetFollowUp ? "lightbulb" : "clock")
                .font(.system(size: 17, weight: .medium))
                .foregroundStyle(Theme.secondaryText)
                .frame(width: 22, height: 22)
                .padding(.top, 2)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 4) {
                Text("Wakes next")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Theme.secondaryText)
                Text(kind(wake.next).map { "\(line(wake.next)) · \($0)" } ?? line(wake.next))
                    .font(.subheadline.weight(.medium))
                if let followUp = wake.followUp {
                    Text("\(kind(followUp) ?? String(localized: "One-time")): \(line(followUp))")
                        .font(.subheadline)
                        .foregroundStyle(Theme.secondaryText)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .surface(radius: Theme.Radius.card)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("tasks.nextWake")
    }

    /// "Follow-up it set itself" wins over "One-time": a Bot's own follow-ups are usually one-time too.
    private func kind(_ wake: NextWake.Wake) -> String? {
        if wake.isSelfSetFollowUp { return String(localized: "Follow-up it set itself") }
        return wake.routine.isOneTime ? String(localized: "One-time") : nil
    }

    private func line(_ wake: NextWake.Wake) -> String {
        let bot = VisibleText.of(roster?.bot(named: wake.bot)?.title ?? wake.bot)
        return "\(TaskFeedFormat.when(wake.at)) · \(bot) · \(VisibleText.of(wake.routine.title))"
    }
}

/// Words the feed's rows and detail share.
enum TaskFeedFormat {
    static func wake(_ reason: WakeReason) -> String {
        switch reason {
        case .routine(let oneTime, let selfSet):
            selfSet ? String(localized: "Follow-up it set itself")
                : oneTime ? String(localized: "One-time routine") : String(localized: "Routine")
        case .card: String(localized: "Board card")
        case .helper: String(localized: "Helper")
        }
    }

    /// "18:00" today, "Tomorrow 08:00", else the day and time.
    static func when(_ date: Date, calendar: Calendar = .current) -> String {
        let time = date.formatted(date: .omitted, time: .shortened)
        if calendar.isDateInToday(date) { return time }
        if calendar.isDateInTomorrow(date) { return String(localized: "Tomorrow \(time)") }
        if calendar.isDateInYesterday(date) { return String(localized: "Yesterday \(time)") }
        return date.formatted(.dateTime.weekday(.abbreviated).day().month(.abbreviated).hour().minute())
    }

    static func bot(_ name: String, roster: BotRoster?) -> String {
        VisibleText.of(roster?.bot(named: name)?.title ?? name)
    }

    /// Compact relative age for the row's trailing timestamp (`12m`, `2h`, `1d`).
    static func shortAge(_ date: Date, now: Date) -> String {
        let seconds = Int(now.timeIntervalSince(date))
        if seconds < 60 { return String(localized: "Now") }
        let minutes = seconds / 60
        if minutes < 60 { return "\(minutes)m" }
        let hours = minutes / 60
        if hours < 24 { return "\(hours)h" }
        let days = hours / 24
        return "\(days)d"
    }

    static func cardColumn(_ column: String) -> String {
        switch column {
        case "running": String(localized: "Running")
        case "review": String(localized: "In review")
        case "blocked": String(localized: "Blocked")
        case "done": String(localized: "Done")
        default: String(localized: "To do")
        }
    }

    static func statusAccessibility(_ status: TaskFeedStatus) -> String {
        switch status {
        case .running: String(localized: "Running")
        case .needsYou: String(localized: "Needs you")
        case .readyForReview: String(localized: "Ready")
        case .blocked: String(localized: "Blocked")
        case .failed: String(localized: "Failed")
        case .idle: String(localized: "Idle")
        }
    }
}
