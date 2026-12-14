import HermesKit
import HermesPush
import SwiftUI

/// A run's detail (`docs/neo-tasks.md` §4): what woke the Bot, its to-dos, its helpers, what it
/// learned and when it runs again, each card shown only when there's something to show, then the
/// run's chat.
struct TaskFeedDetailView: View {
    let model: TaskFeedModel
    let workspace: BotWorkspace
    let entryID: String
    var onBack: (() -> Void)? = nil

    @Environment(AppModel.self) private var app
    @Environment(\.calendar) private var calendar
    @Environment(\.openURL) private var openURL

    var body: some View {
        let entry = model.entries(app: app, calendar: calendar).first { $0.id == entryID }
        VStack(alignment: .leading, spacing: 0) {
            if let onBack {
                HStack {
                    Button {
                        onBack()
                    } label: {
                        Label("Tasks", systemImage: "chevron.left")
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(Theme.secondaryText)
                    }
                    .buttonStyle(.plain)
                    .keyboardShortcut(.escape, modifiers: [])
                    .accessibilityIdentifier("tasks.detailBack")
                    Spacer(minLength: 0)
                }
                .frame(maxWidth: 660, alignment: .leading)
                .padding(.horizontal, 20)
                .padding(.top, 14)
                .padding(.bottom, 6)
                .frame(maxWidth: .infinity)
            }
            if let entry {
                content(entry)
                    .task(id: entry.sessionID) { await model.loadDetail(entry) }
            } else {
                StateMessage(symbol: "checklist", title: String(localized: "This run isn't in Tasks anymore"),
                             message: String(localized: "Tasks shows today and yesterday."))
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .background(Theme.canvas)
        #if os(macOS)
        .frame(minWidth: 0, maxWidth: .infinity, minHeight: 0, maxHeight: .infinity)
        #endif
        .navigationTitle("Run")
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
    }

    private func content(_ entry: TaskFeedEntry) -> some View {
        let detail = entry.sessionID.flatMap { model.details[$0] }
        let conversation = model.loadedConversation(for: entry)
        let todos = conversation.map(\.livePlan).flatMap { $0.isEmpty ? nil : $0 } ?? detail?.todos ?? []
        let liveHelpers = conversation?.helpers.tracker.orderedTeams.flatMap { team in
            team.order.compactMap { team.helpers[$0] }
        } ?? []
        return ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                header(entry)
                wokeFor(entry)
                if entry.sessionID != nil, detail == nil, conversation == nil,
                   !model.unreadableDetails.contains(entry.sessionID ?? "") {
                    SkeletonRows(count: 2)
                }
                if !todos.isEmpty { todosCard(todos) }
                let produced = entry.children.filter { child in
                    switch child.kind {
                    case .artifact, .file, .link, .card: return true
                    case .output, .helper, .skill: return false
                    }
                }
                if !produced.isEmpty { producedCard(produced, entry: entry) }
                if !entry.helpers.isEmpty || !liveHelpers.isEmpty { helpersCard(entry, live: liveHelpers) }
                if entry.isScriptOnly { outputCard(entry) }
                if let skills = detail?.createdSkills, !skills.isEmpty { learnedCard(skills) }
                if entry.card == nil, let next = entry.nextRunAt { thenCard(next) }
                if let session = entry.sessionID {
                    Button("Open the run's chat", systemImage: "bubble.left.and.text.bubble.right") {
                        model.openChat(session, profile: entry.profile ?? entry.bot, title: entry.title)
                    }
                    .cardButton()
                    .frame(minHeight: 44)
                    .accessibilityIdentifier("tasks.openChat")
                }
            }
            .frame(maxWidth: 660, alignment: .leading)
            .padding(20)
            .frame(maxWidth: .infinity)
        }
        .accessibilityIdentifier("tasks.detail")
    }

    private func header(_ entry: TaskFeedEntry) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("\(TaskFeedFormat.bot(entry.bot, roster: workspace.roster)) · \(TaskFeedFormat.wake(entry.wake))")
                .font(.caption.weight(.semibold))
                .foregroundStyle(Theme.secondaryText)
            HStack(alignment: .top, spacing: 10) {
                TaskFeedStatusIndicator(status: entry.status)
                    .padding(.top, 2)
                Text(VisibleText.of(entry.title))
                    .font(.title3.weight(.semibold))
                    .accessibilityAddTraits(.isHeader)
            }
            TaskFeedOutcomeLine(outcome: entry.outcome, status: entry.status, lineLimit: nil)
            if let asked = entry.asked {
                Button {
                    model.openNeedsYou()
                } label: {
                    Text("Asked you: \(VisibleText.of(asked)) · Needs You")
                        .font(.subheadline)
                        .foregroundStyle(Theme.warning)
                        .multilineTextAlignment(.leading)
                        .frame(minHeight: 44, alignment: .leading)
                }
                .buttonStyle(.plain)
            }
        }
    }

    private func wokeFor(_ entry: TaskFeedEntry) -> some View {
        card(title: String(localized: "Woke for")) {
            Text(wokeLine(entry))
                .font(.subheadline)
            if let card = entry.card {
                Button("Open the card", systemImage: "rectangle.on.rectangle") { model.openCard(card) }
                    .frame(minHeight: 44)
            } else if entry.routineID != nil {
                Button("Open routine", systemImage: "calendar.badge.clock") { model.openRoutine(entry) }
                    .frame(minHeight: 44)
            }
        }
    }

    private func wokeLine(_ entry: TaskFeedEntry) -> String {
        let when = entry.startedAt.map { TaskFeedFormat.when($0, calendar: calendar) }
        let what: String = switch entry.wake {
        case .routine: String(localized: "The routine \(VisibleText.of(entry.title))")
        case .card: String(localized: "The card \(VisibleText.of(entry.title))")
        case .helper: String(localized: "Work it handed to a helper: \(VisibleText.of(entry.title))")
        }
        return when.map { "\(what) · \($0)" } ?? what
    }

    private func todosCard(_ todos: [PlanItem]) -> some View {
        let done = todos.filter { $0.status == .completed }.count
        return card(title: String(localized: "To-dos · \(done) of \(todos.count) done")) {
            ForEach(todos) { item in
                Label {
                    Text(VisibleText.of(item.content))
                        .strikethrough(item.status == .cancelled)
                } icon: {
                    Image(systemName: symbol(item.status))
                        .foregroundStyle(item.status == .completed ? Theme.primaryText : Theme.secondaryText)
                }
                .font(.subheadline)
                .accessibilityLabel(Text("\(VisibleText.of(item.content)), \(statusLabel(item.status))"))
            }
        }
    }

    private func producedCard(_ children: [TaskFeedEntry.Child], entry: TaskFeedEntry) -> some View {
        let profile = entry.profile ?? entry.bot
        return card(title: String(localized: "Produced")) {
            ForEach(children) { child in
                TaskFeedChildCard(child: child) {
                    switch child.kind {
                    case .file(_, let path, _):
                        if let session = entry.sessionID {
                            model.openFile(path: path, sessionID: session, profile: profile, title: entry.title)
                        }
                    case .artifact:
                        if let session = entry.sessionID {
                            model.openChat(session, profile: profile, title: entry.title)
                        }
                    case .link(_, let raw):
                        if let url = URL(string: raw), WebLink.isWeb(url) { openURL(url) }
                    case .card(let ref, _):
                        model.openCard(ref)
                    case .output, .helper, .skill:
                        break
                    }
                }
            }
        }
    }

    private func helpersCard(_ entry: TaskFeedEntry, live: [Helper]) -> some View {
        card(title: String(localized: "Helpers")) {
            ForEach(live) { helper in
                HStack(spacing: 6) {
                    if helper.status.isLive {
                        ShimmerText(text: VisibleText.of(helper.goal), font: .subheadline, tone: .row)
                    } else {
                        Text(VisibleText.of(helper.goal)).font(.subheadline).lineLimit(2)
                    }
                }
            }
            ForEach(entry.helpers) { helper in
                Button {
                    model.openChat(helper.sessionID, profile: entry.profile ?? entry.bot, title: helper.title)
                } label: {
                    Label(VisibleText.of(helper.title), systemImage: "person.2")
                        .font(.subheadline)
                        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityHint(Text("Opens the helper's chat"))
            }
        }
    }

    /// A script-only run has no chat: what it printed shows here (§4a), the whole output doc once it
    /// is read, else the start the runs list gives. Bounded, so a long one scrolls inside the card.
    @ViewBuilder
    private func outputCard(_ entry: TaskFeedEntry) -> some View {
        let full = entry.outputID.flatMap { model.outputs[$0] }
        let reading = full == nil && entry.outputID.map { !model.previewOnlyOutputs.contains($0) } == true
        card(title: String(localized: "Output")) {
            if let text = full?.text ?? entry.output {
                ScrollView {
                    Group {
                        if full != nil {
                            // What a script printed, line for line: Markdown would join its lines.
                            Text(VisibleText.of(text))
                                .font(.system(.footnote, design: .monospaced))
                                .textSelection(.enabled)
                        } else {
                            MarkdownView(text: VisibleText.of(text))
                                .font(.subheadline)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .frame(minHeight: 96, maxHeight: 240)
                .scrollBounceBehavior(.basedOnSize)
                .accessibilityIdentifier("tasks.output")
                if let full {
                    if full.isCut {
                        Text("A script ran with no chat. This is the start of what it printed; the rest is too long to show here.")
                            .font(.caption)
                            .foregroundStyle(Theme.secondaryText)
                    }
                } else if !reading {
                    Text("A script ran with no chat. Hermes lists the start of what it printed.")
                        .font(.caption)
                        .foregroundStyle(Theme.secondaryText)
                }
            } else {
                Text("A script ran with no chat, and Hermes lists nothing it printed.")
                    .font(.subheadline)
                    .foregroundStyle(Theme.secondaryText)
            }
        }
        .task(id: entry.outputID) { await model.loadOutput(entry) }
    }

    private func learnedCard(_ skills: [String]) -> some View {
        card(title: String(localized: "Learned")) {
            ForEach(skills, id: \.self) { name in
                Label(String(localized: "Made a skill: \(VisibleText.of(name))"), systemImage: "book.closed")
                    .font(.subheadline)
            }
        }
    }

    private func thenCard(_ next: Date) -> some View {
        card(title: String(localized: "Then")) {
            Text("Runs again \(TaskFeedFormat.when(next, calendar: calendar))")
                .font(.subheadline)
        }
    }

    private func card<Content: View>(title: String, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(title)
                .font(.caption.weight(.semibold))
                .foregroundStyle(Theme.secondaryText)
                .accessibilityAddTraits(.isHeader)
            content()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .surface(radius: Theme.Radius.card)
    }

    private func symbol(_ status: PlanItem.Status) -> String {
        switch status {
        case .completed: "checkmark.circle.fill"
        case .inProgress: "circle.dashed"
        case .cancelled: "xmark.circle"
        case .pending: "circle"
        }
    }

    private func statusLabel(_ status: PlanItem.Status) -> String {
        switch status {
        case .completed: String(localized: "done")
        case .inProgress: String(localized: "in progress")
        case .cancelled: String(localized: "cancelled")
        case .pending: String(localized: "to do")
        }
    }
}
