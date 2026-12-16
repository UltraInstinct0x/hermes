import HermesKit
import HermesPush
import SwiftUI

/// Routines with Bot Mode (`docs/neo-tasks.md` §10): every scheduled job the gateway has, filtered
/// from the title (iPhone) or the toolbar (iPad, Mac) to Automations (the gateway's jobs no Bot
/// owns), All or one Bot, each row labelled with its owner. The gateway's own jobs open, pause, run and delete as in Routines without Bot Mode
/// (`TasksView`); a Bot's as in that Bot's Routines sheet.
struct RoutineBoardScreen: View {
    let workspace: BotWorkspace
    var showsBack = false

    @Environment(AppModel.self) private var app
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    /// The gateway's job open over the list.
    @State private var opened: CronJob?
    /// The Bot New Routine is open for, with what it opens with.
    @State private var adding: NewRoutineTarget?
    /// New Task for the gateway's own job, and what it opens with.
    @State private var isCreatingTask = false
    @State private var prefill: TaskPrefill?
    /// The Bot whose past runs are open.
    @State private var pastRuns: String?
    /// A past run picked there: it opens once Past runs has gone.
    @State private var pendingRun: RoutineRunOpening?
    @State private var removing: RoutineBoard.Row?
    #if os(iOS)
    @State private var composerDraft = ""
    @Environment(\.horizontalSizeClass) private var sizeClass
    #endif

    private var model: RoutineBoardModel { app.routineBoard(for: workspace) }

    var body: some View {
        let model = model
        let rows = model.rows
        List {
            if !model.shownGaps.isEmpty {
                Section { coverage(model) }
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
            }
            if !model.hasLoaded, rows.isEmpty {
                Section { SkeletonRows(count: 4) }
                    .listRowBackground(Color.clear)
            } else if rows.isEmpty {
                Section { empty(model) }
                    .listRowBackground(Color.clear)
            } else {
                Section {
                    ForEach(rows) { row in
                        routineRow(row)
                    }
                }
            }
            if model.showsSuggestions {
                Section("Suggested") {
                    if let failure = model.suggestionFailure {
                        VStack(alignment: .leading, spacing: 6) {
                            Text(failure)
                                .font(.footnote)
                                .foregroundStyle(Theme.secondaryText)
                            Button("Check again") { Task { await model.refresh() } }
                                .buttonStyle(.borderless)
                                .disabled(model.isChecking || model.changingSuggestion != nil)
                        }
                    }
                    ForEach(model.suggestions) { suggestion in
                        suggestionRow(suggestion, model: model)
                    }
                }
            }
            if case .bot(let bot) = model.shownPill, !rows.isEmpty {
                Section {
                    Button {
                        pastRuns = bot
                    } label: {
                        Label("Past runs", systemImage: "clock.arrow.circlepath")
                    }
                    .accessibilityIdentifier("routines.pastRuns")
                }
            }
            if !model.unservedBots.isEmpty {
                Section {
                    let names = model.unservedBots.map { VisibleText.of($0.title) }.formatted(.list(type: .and))
                    Text("Not served by this gateway: \(names). Their routines don't run.")
                        .font(.footnote)
                        .foregroundStyle(Theme.secondaryText)
                        .accessibilityIdentifier("routines.unserved")
                }
                .listRowBackground(Color.clear)
            }
            #if os(iOS)
            NeoHeaderListTapRow()
            #endif
        }
        #if os(macOS)
        .listStyle(.inset)
        #else
        .listStyle(.insetGrouped)
        .neoScreenHeader(id: "routines.header", enabled: sizeClass == .compact, showsBack: showsBack) {
            NeoFilterTitle(title: String(localized: "Routines"), active: model.shownPill == .all ? nil : pillTitle(model.shownPill),
                           label: String(localized: "Filter routines")) { pillPicker(model) }
        } actions: {
            newButton(model).labelStyle(NeoHeaderIconLabelStyle())
                .accessibilityIdentifier("routines.new")
        }
        .neoComposer(workspace: workspace, place: .routines, query: $composerDraft, create: { isCreatingTask = true })
        #endif
        .animation(reduceMotion ? nil : Theme.cardMotion, value: rows.map(\.id))
        .background(Theme.canvas)
        .navigationTitle("Routines")
        .neoPlaceScroll("routines.\(workspace.id)")
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("routines.content")
        .toolbar {
            #if os(macOS)
            ToolbarItem(placement: .primaryAction) { filterMenu(model) }
            ToolbarItem(placement: .primaryAction) { newButton(model) }
            #else
            if sizeClass != .compact {
                ToolbarItem(placement: .primaryAction) { filterMenu(model) }
                ToolbarItem(placement: .primaryAction) { newButton(model) }
            }
            #endif
        }
        .modifier(DeleteDialog(removing: $removing, shows: opened == nil, delete: delete))
        .refreshable { await model.refresh() }
        .task(id: LoadTrigger(workspace: workspace)) { await model.refresh() }
        .task(id: model.tasks.refreshInterval) {
            // While a gateway job runs or a Run Now waits, its row follows the run (`docs/tasks.md` §1).
            guard let interval = model.tasks.refreshInterval else { return }
            while !Task.isCancelled {
                try? await Task.sleep(for: interval)
                guard !Task.isCancelled else { return }
                await model.refreshGatewayJobs()
            }
        }
        .task(id: workspace.pendingNewTask) {
            // Something suggested a task (setup's morning briefing, ⌘N): New Task, filled in, as
            // without Bot Mode.
            guard let pending = workspace.pendingNewTask else { return }
            workspace.pendingNewTask = nil
            prefill = pending
            isCreatingTask = true
        }
        .sheet(isPresented: $isCreatingTask, onDismiss: { prefill = nil }) {
            #if os(macOS)
            NewTaskView(prefill: prefill) { draft in
                Task { await model.tasks.create(draft, client: workspace.client) }
            }
            #else
            NavigationStack {
                NewTaskView(prefill: prefill) { draft in
                    Task { await model.tasks.create(draft, client: workspace.client) }
                }
            }
            #endif
        }
        .navigationDestination(item: $opened) { job in
            TaskDetailPane(job: job, model: model.tasks, workspace: workspace, togglePause: togglePause, runNow: runNow,
                           remove: { removing = RoutineBoard.Row(owner: .automations, job: .gateway($0)) }, isPushed: true)
                .background(Theme.groupedBackground)
                .modifier(DeleteDialog(removing: $removing, shows: true, delete: delete))
        }
        .navigationDestination(item: $adding) { target in
            if let roster = workspace.roster {
                // Save comes straight back here: the routine shows in the list and settles there.
                NewRoutineView(roster: roster, botName: target.bot, draft: target.draft) { saved in
                    adding = nil
                    Task { await model.model(for: target.bot)?.add(saved) }
                }
            }
        }
        .navigationDestination(item: $pastRuns) { bot in
            if let roster = workspace.roster {
                // The runs are read in the Bot's profile, and each opens there.
                RoutineRunsView(roster: roster, botName: bot, routines: model.model(for: bot)?.routines ?? [],
                                gatewayProfile: bot) { run, title in
                    // Back to Routines first; the chat opens once the page has gone, so it never
                    // opens under it.
                    pendingRun = RoutineRunOpening(run: run, title: title, bot: bot)
                    pastRuns = nil
                }
                .onDisappear {
                    guard let run = pendingRun else { return }
                    pendingRun = nil
                    run.open(in: workspace)
                }
            }
        }
        .alert(model.refusal?.change.title ?? "", isPresented: refusalBinding(model), presenting: model.refusal) { refusal in
            refusalButtons(refusal, model: model)
        } message: { refusal in
            Text(refusal.change.message)
        }
    }

    // MARK: Rows

    private func suggestionRow(_ suggestion: RoutineSuggestion, model: RoutineBoardModel) -> some View {
        let title = VisibleText.of(suggestion.title)
        let schedule = ScheduleText.humanize(VisibleText.of(suggestion.schedule))
        return VStack(alignment: .leading, spacing: 6) {
            Text(title)
                .font(.headline)
            Text(VisibleText.of(suggestion.description))
                .font(.subheadline)
                .foregroundStyle(Theme.secondaryText)
            HStack {
                if !schedule.isEmpty {
                    Label(schedule, systemImage: "clock")
                }
                suggestionSource(suggestion.source)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 3)
                    .background(Theme.secondaryText.opacity(0.12), in: Capsule())
            }
            .font(.caption)
            .foregroundStyle(Theme.secondaryText)
            HStack {
                Button("Add") { Task { await model.changeSuggestion(suggestion, action: .add) } }
                    .buttonStyle(.bordered)
                    .accessibilityLabel(Text("Add \(title)"))
                    .accessibilityIdentifier("routines.suggestion.\(suggestion.id).add")
                Button("Dismiss") { Task { await model.changeSuggestion(suggestion, action: .dismiss) } }
                    .buttonStyle(.borderless)
                    .accessibilityLabel(Text("Dismiss \(title)"))
                    .accessibilityIdentifier("routines.suggestion.\(suggestion.id).dismiss")
            }
            .disabled(model.changingSuggestion != nil)
        }
        .padding(.vertical, 4)
    }

    private func suggestionSource(_ source: String) -> Text {
        switch source {
        case "catalog": Text("Catalog")
        case "blueprint": Text("Skill")
        case "usage": Text("Usage")
        case "integration": Text("Integration")
        default: Text("Suggestion")
        }
    }

    @ViewBuilder
    private func routineRow(_ row: RoutineBoard.Row) -> some View {
        switch row.job {
        case .gateway(let job):
            gatewayRow(job, owner: row.owner, row: row)
        case .bot(let bot, let routine):
            botRow(routine, bot: bot, row: row)
        }
    }

    private func gatewayRow(_ job: CronJob, owner: RoutineBoard.Owner, row: RoutineBoard.Row) -> some View {
        let tasks = model.tasks
        let isAdding = tasks.isAdding(job)
        var shown = job
        shown.name = RoutineBoard.title(of: job)
        return Button {
            opened = job
        } label: {
            VStack(alignment: .leading, spacing: 2) {
                Text(ownerTitle(owner))
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Theme.secondaryText)
                TaskRow(job: shown, isAdding: isAdding, isStarting: tasks.starting.contains(job.id))
            }
        }
        .buttonStyle(.plain)
        .accessibilityIdentifier("routines.row")
        .swipeActions(edge: .trailing) {
            if !isAdding {
                Button(role: .destructive) {
                    removing = row
                } label: {
                    Label("Delete", systemImage: "trash")
                }
                Button {
                    togglePause(job)
                } label: {
                    Label(job.isPaused ? "Resume" : "Pause", systemImage: job.isPaused ? "play" : "pause")
                }
                .tint(Theme.warning)
            }
        }
        .contextMenu {
            if !isAdding {
                TaskActions(job: job, togglePause: togglePause, runNow: runNow, remove: { _ in removing = row })
            }
        }
        .taskAccessibilityActions(job, isAdding: isAdding, togglePause: togglePause, runNow: runNow, remove: { _ in removing = row })
    }

    private func botRow(_ routine: BotRoutine, bot: String, row: RoutineBoard.Row) -> some View {
        let routines = model.model(for: bot)
        let isAdding = routines?.isAdding(routine) ?? false
        return RoutineBoardRow(routine: routine, botTitle: botTitle(bot), isAdding: isAdding,
                               isStarting: routines?.starting.contains(routine.id) ?? false) { paused in
            Task { await routines?.setPaused(routine, paused) }
        }
        .contextMenu {
            if !isAdding { botActions(routine, bot: bot, row: row) }
        }
        .swipeActions(edge: .trailing) {
            if !isAdding {
                Button(role: .destructive) {
                    removing = row
                } label: {
                    Label("Delete", systemImage: "trash")
                }
                Button {
                    Task { await routines?.runNow(routine) }
                } label: {
                    Label("Run Now", systemImage: "play")
                }
                .tint(Theme.success)
            }
        }
        .accessibilityActions {
            if !isAdding { botActions(routine, bot: bot, row: row) }
        }
    }

    @ViewBuilder
    private func botActions(_ routine: BotRoutine, bot: String, row: RoutineBoard.Row) -> some View {
        let routines = model.model(for: bot)
        Button("Run Now", systemImage: "play") {
            Task { await routines?.runNow(routine) }
        }
        Button(routine.isPaused ? "Resume" : "Pause", systemImage: routine.isPaused ? "play.circle" : "pause.circle") {
            Task { await routines?.setPaused(routine, !routine.isPaused) }
        }
        Button("Past Runs", systemImage: "clock.arrow.circlepath") { pastRuns = bot }
        Divider()
        Button("Delete…", systemImage: "trash", role: .destructive) { removing = row }
    }

    // MARK: Filter, coverage, empty

    /// Whose routines show: All, Automations (the gateway's own), or one Bot. In the title on
    /// iPhone, a toolbar button on iPad and Mac.
    private func pillPicker(_ model: RoutineBoardModel) -> some View {
        Picker("Show routines of", selection: Binding(get: { model.shownPill }, set: { model.pill = $0 })) {
            ForEach(model.pills) { pill in
                Text(pillTitle(pill)).tag(pill)
            }
        }
        .pickerStyle(.inline)
        .labelsHidden()
    }

    private func filterMenu(_ model: RoutineBoardModel) -> some View {
        NeoFilterToolbarMenu(isFiltered: model.shownPill != .all, label: String(localized: "Filter routines"),
                             identifier: "routines.filter") { pillPicker(model) }
    }

    private func coverage(_ model: RoutineBoardModel) -> some View {
        var single = false
        if case .bot = model.shownPill { single = true }
        let names = TaskFeedCoverage.phrases(model.shownGaps, single: single) { botTitle($0) }
        let status = SetupStatus.unknown(id: "routines.coverage", title: String(localized: "Routines"),
                                         reason: String(localized: "Couldn't check: \(names.joined(separator: ", ")). Routines from there may be missing."))
        return SetupNote(status: status, actionTitle: model.isChecking ? String(localized: "Checking…") : String(localized: "Check again")) {
            Task { await model.refresh() }
        }
        .disabled(model.isChecking)
        .accessibilityIdentifier("routines.coverage")
    }

    private func empty(_ model: RoutineBoardModel) -> some View {
        let automations = model.shownPill == .automations
        return VStack(alignment: .leading, spacing: 4) {
            Label(automations ? "No automations" : "No routines yet", systemImage: "alarm")
                .font(.subheadline.weight(.medium))
            Text(automations
                 ? "Jobs the gateway runs for no Bot show here: a nightly backup check, a morning briefing."
                 : "A morning briefing, a weekly report, a reminder in an hour: it runs on schedule and posts the result.")
                .font(.subheadline)
                .foregroundStyle(Theme.secondaryText)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("routines.empty")
    }

    @ViewBuilder
    private func newButton(_ model: RoutineBoardModel) -> some View {
        switch model.shownPill {
        case .bot(let bot):
            Button {
                adding = NewRoutineTarget(bot: bot, draft: RoutineDraft())
            } label: {
                Label("New Routine", systemImage: "plus")
            }
            .accessibilityLabel("New Routine")
            .disabled(workspace.roster?.isConnected != true)
        case .automations:
            Button {
                isCreatingTask = true
            } label: {
                Label("New Automation", systemImage: "plus")
            }
            .accessibilityLabel("New Automation")
        case .all:
            Menu {
                Button("Automation") { isCreatingTask = true }
                Section("For a Bot") {
                    ForEach(model.bots) { bot in
                        Button(VisibleText.of(bot.title)) { adding = NewRoutineTarget(bot: bot.name, draft: RoutineDraft()) }
                            .disabled(workspace.roster?.isConnected != true)
                    }
                }
            } label: {
                Label("New Routine", systemImage: "plus")
            }
            .menuIndicator(.hidden)
            .accessibilityLabel("New Routine")
            .accessibilityHint("Choose who runs it")
        }
    }

    @ViewBuilder
    private func refusalButtons(_ refusal: RoutineBoardRefusal, model: RoutineBoardModel) -> some View {
        if let bot = refusal.bot, let draft = model.model(for: bot)?.refusedDraft {
            Button("Edit Routine") {
                model.model(for: bot)?.refusedDraft = nil
                adding = NewRoutineTarget(bot: bot, draft: draft)
            }
            Button("Discard", role: .cancel) { model.model(for: bot)?.refusedDraft = nil }
        } else if refusal.bot == nil, let draft = model.tasks.refusedDraft {
            Button("Edit Task") {
                model.tasks.refusedDraft = nil
                prefill = draft
                isCreatingTask = true
            }
            Button("Discard", role: .cancel) { model.tasks.refusedDraft = nil }
        } else {
            Button("OK", role: .cancel) {}
        }
    }

    // MARK: Actions

    private func togglePause(_ job: CronJob) {
        Task { await model.tasks.setPaused(job, !job.isPaused, client: workspace.client) }
    }

    private func runNow(_ job: CronJob) {
        Task { await model.tasks.runNow(job, client: workspace.client) }
    }

    private func delete(_ row: RoutineBoard.Row) {
        switch row.job {
        case .gateway(let job):
            if opened?.id == job.id { opened = nil }
            Task { await model.tasks.remove(job, client: workspace.client) }
        case .bot(let bot, let routine):
            Task { await model.model(for: bot)?.remove(routine) }
        }
    }

    private func pillTitle(_ pill: RoutineBoard.Pill) -> String {
        switch pill {
        case .all: String(localized: "All")
        case .bot(let name): botTitle(name)
        case .automations: String(localized: "Automations")
        }
    }

    private func ownerTitle(_ owner: RoutineBoard.Owner) -> String {
        switch owner {
        case .bot(let name): botTitle(name)
        case .automations: String(localized: "Automation")
        }
    }

    private func botTitle(_ bot: String) -> String {
        VisibleText.of(workspace.roster?.bot(named: bot)?.title ?? bot)
    }

    private func refusalBinding(_ model: RoutineBoardModel) -> Binding<Bool> {
        Binding(get: { model.refusal != nil }, set: { if !$0 { model.clearRefusal() } })
    }

    /// What Routines reads again for: the gateway coming online or going offline, a new address,
    /// or Bot Mode connecting.
    private struct LoadTrigger: Equatable {
        let address: URL
        let isOnline: Bool
        let botMode: Bool?

        init(workspace: BotWorkspace) {
            address = workspace.bot.baseURL
            isOnline = workspace.connection.isOnline
            botMode = workspace.roster?.isConnected
        }
    }
}

/// Delete's confirmation for either kind of job. A list a pushed detail covers can't show it, so
/// the detail asks while it's open (as `TasksView` does).
private struct DeleteDialog: ViewModifier {
    @Binding var removing: RoutineBoard.Row?
    let shows: Bool
    let delete: (RoutineBoard.Row) -> Void

    func body(content: Content) -> some View {
        content.alert(title, isPresented: Binding(get: { shows && removing != nil }, set: { if !$0 { removing = nil } }),
                      presenting: removing) { row in
            Button("Delete", role: .destructive) { delete(row) }
            Button("Cancel", role: .cancel) {}
        } message: { _ in
            Text("Hermes won't run it again.")
        }
    }

    private var title: String {
        switch removing?.job {
        case .gateway(let job): String(localized: "Delete “\(RoutineBoard.title(of: job))”?")
        case .bot(_, let routine): String(localized: "Delete “\(routine.title)”?")
        case nil: ""
        }
    }
}

/// New Routine's Bot and what it opens with.
private struct NewRoutineTarget: Hashable, Identifiable {
    let bot: String
    let draft: RoutineDraft

    var id: String { bot }

    static func == (lhs: Self, rhs: Self) -> Bool { lhs.bot == rhs.bot && lhs.draft == rhs.draft }
    func hash(into hasher: inout Hasher) { hasher.combine(bot) }
}

/// One routine with its Bot: the Bot and schedule, the title, what it does, how it stands, and the
/// switch (`RoutinesView`'s row, with the Bot).
private struct RoutineBoardRow: View {
    let routine: BotRoutine
    let botTitle: String
    let isAdding: Bool
    let isStarting: Bool
    let setPaused: (Bool) -> Void

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text("\(botTitle) · \(RoutineSchedule.describe(routine.schedule))")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Theme.secondaryText)
                Text(VisibleText.of(routine.title))
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(routine.isPaused ? Theme.secondaryText : Theme.primaryText)
                if !routine.promptPreview.isEmpty {
                    Text(VisibleText.of(routine.promptPreview))
                        .font(.caption)
                        .foregroundStyle(Theme.tertiaryText)
                        .lineLimit(2)
                }
                status
                    .font(.caption2)
                if let issue = routine.issue, routine.hasFailed {
                    Text(VisibleText.of(issue))
                        .font(.caption2)
                        .foregroundStyle(Theme.secondaryText)
                        .lineLimit(2)
                }
            }
            Spacer(minLength: 8)
            Toggle("Enabled", isOn: Binding(get: { !routine.isPaused }, set: { setPaused(!$0) }))
                .labelsHidden()
                .toggleStyle(.switch)
                .tint(Theme.success)
                .disabled(isAdding)
                .accessibilityLabel("\(VisibleText.of(routine.title)) on")
        }
        .padding(.vertical, 4)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("routines.row")
    }

    @ViewBuilder
    private var status: some View {
        // Still words, not a spinner: the change is shown, the gateway settles it.
        if isAdding {
            Text("Adding…").foregroundStyle(Theme.tertiaryText)
        } else if isStarting {
            Text("Starting…").foregroundStyle(Theme.tertiaryText)
        } else if routine.hasFailed {
            Label("Last run failed", systemImage: "exclamationmark.triangle.fill")
                .foregroundStyle(Theme.danger)
        } else if routine.isPaused {
            Label("Paused", systemImage: "pause.fill")
                .foregroundStyle(Theme.warning)
        } else if let next = routine.nextRunAt {
            Text("Runs \(next.formatted(.relative(presentation: .named)))")
                .foregroundStyle(Theme.tertiaryText)
        }
    }
}
