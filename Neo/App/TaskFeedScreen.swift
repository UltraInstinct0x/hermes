import HermesKit
import HermesPush
import SwiftUI

/// Tasks (`docs/neo-tasks.md`): each Bot's run log for this window's gateway. The Bot chips, the
/// next wake, then Now, Today and Yesterday. A row opens its run's detail in place.
struct TaskFeedScreen: View {
    let workspace: BotWorkspace

    @Environment(AppModel.self) private var app
    @Environment(WindowRouter.self) private var router: WindowRouter?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.calendar) private var calendar
    @Environment(\.horizontalSizeClass) private var horizontalSizeClass
    @State private var opened: String?
    @State private var showsRoutines = false

    private var model: TaskFeedModel { app.taskFeed(for: workspace) }

    var body: some View {
        let model = model
        let now = Date.now
        let entries = model.entries(app: app, now: now, calendar: calendar)
        let sections = TaskFeedSections.sections(entries, now: now, calendar: calendar)
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 12) {
                if workspace.roster == nil {
                    unlinked
                } else {
                    if model.bots.count > 1 { chips(model) }
                    // On iPhone Routines shares the nav's slot 2 with Tasks: its row heads Tasks, as
                    // the sidebar's row does on iPad and Mac (`docs/neo-interface.md`).
                    if horizontalSizeClass == .compact { routinesRow }
                    if !model.hasLoaded {
                        SkeletonRows(count: 4)
                    } else {
                        if let wake = model.nextWake { NextWakeCard(wake: wake, roster: workspace.roster) }
                        if !model.shownGaps.isEmpty { coverage(model) }
                        if sections.isEmpty {
                            empty
                        }
                        ForEach(sections, id: \.0) { item in
                            Text(title(item.0))
                                .font(.subheadline.weight(.semibold))
                                .foregroundStyle(Theme.secondaryText)
                                .padding(.top, 6)
                                .accessibilityAddTraits(.isHeader)
                            ForEach(item.1) { entry in
                                TaskFeedRow(entry: entry, roster: workspace.roster) {
                                    opened = entry.id
                                } openNeedsYou: {
                                    model.openNeedsYou()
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
        }
        .background(Theme.canvas)
        .navigationTitle("Tasks")
        .neoPlaceScroll("tasks.\(workspace.id)")
        .accessibilityIdentifier("tasks.feedContent")
        .refreshable { await model.refresh() }
        .onAppear { model.start() }
        .onDisappear { model.stop() }
        .onChange(of: workspace.roster?.isConnected) { _, connected in
            if connected == true { Task { await model.refresh() } }
        }
        .navigationDestination(item: $opened) { id in
            TaskFeedDetailView(model: model, workspace: workspace, entryID: id)
        }
        .navigationDestination(isPresented: $showsRoutines) {
            RoutineBoardScreen(workspace: workspace)
        }
        .neoNavUnwinds {
            opened = nil
            showsRoutines = false
        }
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

    private func chips(_ model: TaskFeedModel) -> some View {
        ScrollView(.horizontal) {
            HStack(spacing: 8) {
                chip(String(localized: "All Bots"), selected: model.chosenBot == nil) { model.chosenBot = nil }
                ForEach(model.bots) { bot in
                    chip(VisibleText.of(bot.title), selected: model.chosenBot == bot.name) {
                        model.chosenBot = model.chosenBot == bot.name ? nil : bot.name
                    }
                }
            }
            .padding(.vertical, 2)
        }
        .scrollIndicators(.hidden)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Bots")
    }

    private func chip(_ title: String, selected: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.subheadline.weight(.medium))
                .lineLimit(1)
                .padding(.horizontal, 14)
                .frame(minHeight: 44)
                .foregroundStyle(selected ? Theme.canvas : Theme.primaryText)
                .background(selected ? Theme.primaryText : Theme.secondaryText.opacity(0.12), in: Capsule())
        }
        .buttonStyle(PressableStyle())
        .accessibilityAddTraits(selected ? .isSelected : [])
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
            Text("When a Bot wakes for a routine, a card or a message, it shows here.")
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
}

/// When the shown Bots wake next (`docs/neo-tasks.md` §1), and the next follow-up: one a Bot set for
/// itself, else one set to run once.
private struct NextWakeCard: View {
    let wake: NextWake
    let roster: BotRoster?

    var body: some View {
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
        case .platform(let source): SessionSource(source)?.label ?? source.capitalized
        case .chat: String(localized: "Chat")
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
}
