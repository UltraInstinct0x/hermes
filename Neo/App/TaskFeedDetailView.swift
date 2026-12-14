import HermesKit
import HermesPush
import SwiftUI

/// A run's detail (`docs/neo-tasks.md` §4): editorial summary, a step checklist of what the Bot
/// is doing or did, a timeline of decisions and updates, and a Resources list for everything it
/// produced or connects to.
struct TaskFeedDetailView: View {
    let model: TaskFeedModel
    let workspace: BotWorkspace
    let entryID: String
    var onBack: (() -> Void)? = nil

    @Environment(AppModel.self) private var app
    @Environment(\.calendar) private var calendar
    @Environment(\.openURL) private var openURL
    @State private var isRefreshing = false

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
        let produced = entry.children.filter { child in
            switch child.kind {
            case .artifact, .file, .link, .card: return true
            case .output, .helper, .skill: return false
            }
        }
        let steps = buildSteps(entry: entry, todos: todos, liveHelpers: liveHelpers, detail: detail)
        let updates = buildUpdates(entry: entry, detail: detail)

        return ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                header(entry, detail: detail)

                if entry.sessionID != nil, detail == nil, conversation == nil,
                   !model.unreadableDetails.contains(entry.sessionID ?? "") {
                    SkeletonRows(count: 2)
                }

                if !steps.isEmpty {
                    stepsSection(entry: entry, steps: steps)
                }

                TaskDetailWaveDivider()
                    .stroke(Theme.separator.opacity(0.75), style: StrokeStyle(lineWidth: 1.25, lineCap: .round))
                    .frame(height: 8)
                    .accessibilityHidden(true)

                if !updates.isEmpty || entry.isScriptOnly {
                    updatesSection(entry: entry, updates: updates)
                }

                resourcesSection(entry: entry, produced: produced)
            }
            .frame(maxWidth: 660, alignment: .leading)
            .padding(.horizontal, 22)
            .padding(.vertical, 18)
            .frame(maxWidth: .infinity)
        }
        .accessibilityIdentifier("tasks.detail")
    }

    // MARK: - Editorial Header

    private func header(_ entry: TaskFeedEntry, detail: TaskFeedDetail?) -> some View {
        let botName = TaskFeedFormat.bot(entry.bot, roster: workspace.roster)
        let summary = narrativeSummary(entry: entry, detail: detail)
        let lastUpdated = (entry.endedAt ?? entry.startedAt).map {
            String(localized: "Last updated \(TaskFeedFormat.when($0, calendar: calendar))")
        }
        return VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 12) {
                Text(VisibleText.of(entry.title))
                    .font(.title2.weight(.bold))
                    .foregroundStyle(Theme.primaryText)
                    .multilineTextAlignment(.leading)
                    .accessibilityAddTraits(.isHeader)
                Spacer(minLength: 8)
                Button {
                    guard !isRefreshing else { return }
                    isRefreshing = true
                    Task {
                        await model.refresh()
                        let latest = model.entries(app: app, calendar: calendar).first { $0.id == entryID } ?? entry
                        await model.loadDetail(latest, force: true)
                        isRefreshing = false
                    }
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(Theme.secondaryText)
                        .frame(width: 30, height: 30)
                        .background(Theme.surfaceRaised, in: Circle())
                }
                .buttonStyle(.plain)
                .disabled(isRefreshing)
                .accessibilityLabel(String(localized: "Refresh run"))
            }

            if !summary.isEmpty {
                Text(VisibleText.of(summary))
                    .font(.body)
                    .foregroundStyle(Theme.primaryText.opacity(0.9))
                    .lineSpacing(3)
                    .fixedSize(horizontal: false, vertical: true)
            }

            HStack(spacing: 6) {
                TaskFeedStatusIndicator(status: entry.status)
                    .scaleEffect(0.8)
                Text([botName, TaskFeedFormat.wake(entry.wake), lastUpdated].compactMap { $0 }.joined(separator: " · "))
                    .font(.footnote)
                    .foregroundStyle(Theme.secondaryText)
            }
            .padding(.top, 2)
        }
    }

    // MARK: - What <Bot> is doing / did

    private struct DetailStep: Identifiable {
        enum State {
            case completed
            case active(TaskFeedStatus)
            case pending
            case cancelled
        }
        let id: String
        let title: String
        let subtitle: String?
        let state: State
        let action: (() -> Void)?
    }

    private func stepsSection(entry: TaskFeedEntry, steps: [DetailStep]) -> some View {
        let botName = TaskFeedFormat.bot(entry.bot, roster: workspace.roster)
        let isActive = entry.status == .running || entry.status == .needsYou
        let heading = isActive
            ? String(localized: "What \(botName) is doing")
            : String(localized: "What \(botName) did")

        return VStack(alignment: .leading, spacing: 14) {
            Text(heading)
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(Theme.primaryText)
                .accessibilityAddTraits(.isHeader)

            VStack(alignment: .leading, spacing: 14) {
                ForEach(steps) { step in
                    if let action = step.action {
                        Button(action: action) {
                            stepRow(step)
                        }
                        .buttonStyle(.plain)
                    } else {
                        stepRow(step)
                    }
                }
            }
        }
    }

    private func stepRow(_ step: DetailStep) -> some View {
        let isHighlighted: Bool = {
            if case .active = step.state { return true }
            return false
        }()
        return HStack(alignment: .top, spacing: 12) {
            stepIcon(step.state)
                .frame(width: 20, height: 20)
                .padding(.top, 1)
            VStack(alignment: .leading, spacing: 3) {
                Text(VisibleText.of(step.title))
                    .font(.callout.weight(isHighlighted ? .semibold : .regular))
                    .foregroundStyle(isHighlighted ? Theme.primaryText : Theme.primaryText.opacity(0.88))
                    .strikethrough({
                        if case .cancelled = step.state { return true }
                        return false
                    }())
                    .multilineTextAlignment(.leading)
                if let subtitle = step.subtitle, !subtitle.isEmpty {
                    Text(VisibleText.of(subtitle))
                        .font(.footnote)
                        .foregroundStyle(Theme.secondaryText)
                        .multilineTextAlignment(.leading)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder
    private func stepIcon(_ state: DetailStep.State) -> some View {
        switch state {
        case .completed:
            Image(systemName: "checkmark.circle.fill")
                .font(.system(size: 16))
                .foregroundStyle(Theme.secondaryText.opacity(0.75))
        case .active(let status):
            TaskFeedStatusIndicator(status: status)
                .scaleEffect(0.88)
        case .pending:
            Image(systemName: "circle.dashed")
                .font(.system(size: 16))
                .foregroundStyle(Theme.secondaryText.opacity(0.65))
        case .cancelled:
            Image(systemName: "xmark.circle")
                .font(.system(size: 16))
                .foregroundStyle(Theme.secondaryText.opacity(0.65))
        }
    }

    // MARK: - Decisions and updates

    private struct TimelineUpdate: Identifiable {
        let id: String
        let title: String
        let source: String?
        let timestamp: String?
        let accent: Color?
        let action: (() -> Void)?
    }

    private func updatesSection(entry: TaskFeedEntry, updates: [TimelineUpdate]) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(String(localized: "Decisions and updates"))
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(Theme.primaryText)
                .accessibilityAddTraits(.isHeader)

            VStack(alignment: .leading, spacing: 14) {
                ForEach(updates) { item in
                    if let action = item.action {
                        Button(action: action) {
                            timelineRow(item)
                        }
                        .buttonStyle(.plain)
                    } else {
                        timelineRow(item)
                    }
                }
                if entry.isScriptOnly {
                    outputBlock(entry)
                }
            }
        }
    }

    private func timelineRow(_ item: TimelineUpdate) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Circle()
                .fill(item.accent ?? Theme.secondaryText.opacity(0.7))
                .frame(width: 6, height: 6)
                .padding(.top, 7)
                .frame(width: 14, alignment: .center)
            VStack(alignment: .leading, spacing: 3) {
                Group {
                    if let source = item.source, !source.isEmpty {
                        let titleText = Text(VisibleText.of(item.title))
                            .foregroundStyle(item.accent ?? Theme.primaryText)
                        let sourceText = Text("· \(VisibleText.of(source))")
                            .foregroundStyle(Theme.secondaryText)
                        Text("\(titleText) \(sourceText)")
                    } else {
                        Text(VisibleText.of(item.title))
                            .foregroundStyle(item.accent ?? Theme.primaryText)
                    }
                }
                .font(.callout)
                .multilineTextAlignment(.leading)

                if let timestamp = item.timestamp, !timestamp.isEmpty {
                    Text(timestamp)
                        .font(.footnote)
                        .foregroundStyle(Theme.secondaryText)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    /// A script-only run has no chat: what it printed shows here (§4a), the whole output doc once it
    /// is read, else the start the runs list gives. Bounded, so a long one scrolls inside the block.
    @ViewBuilder
    private func outputBlock(_ entry: TaskFeedEntry) -> some View {
        let full = entry.outputID.flatMap { model.outputs[$0] }
        let reading = full == nil && entry.outputID.map { !model.previewOnlyOutputs.contains($0) } == true
        VStack(alignment: .leading, spacing: 8) {
            Text(String(localized: "Output"))
                .font(.caption.weight(.semibold))
                .foregroundStyle(Theme.secondaryText)
            if let text = full?.text ?? entry.output {
                ScrollView {
                    Group {
                        if full != nil {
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
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .surface(radius: Theme.Radius.card)
        .task(id: entry.outputID) { await model.loadOutput(entry) }
    }

    // MARK: - Resources

    private func resourcesSection(entry: TaskFeedEntry, produced: [TaskFeedEntry.Child]) -> some View {
        let profile = entry.profile ?? entry.bot
        let hasAny = !produced.isEmpty || !entry.helpers.isEmpty || entry.sessionID != nil || entry.card != nil || entry.routineID != nil
        return Group {
            if hasAny {
                VStack(alignment: .leading, spacing: 12) {
                    Text(String(localized: "Resources"))
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(Theme.primaryText)
                        .accessibilityAddTraits(.isHeader)

                    VStack(alignment: .leading, spacing: 10) {
                        ForEach(produced) { child in
                            resourceRow(
                                symbol: childSymbol(child.kind),
                                title: child.title,
                                subtitle: childSubtitle(child.kind)
                            ) {
                                openProduced(child, entry: entry, profile: profile)
                            }
                            .accessibilityIdentifier("tasks.child.\(child.id)")
                        }

                        ForEach(entry.helpers) { helper in
                            resourceRow(
                                symbol: "person.2",
                                title: helper.title,
                                subtitle: String(localized: "Helper chat")
                            ) {
                                model.openChat(helper.sessionID, profile: profile, title: helper.title)
                            }
                        }

                        if let card = entry.card {
                            resourceRow(
                                symbol: "rectangle.on.rectangle",
                                title: entry.title,
                                subtitle: String(localized: "Board card")
                            ) {
                                model.openCard(card)
                            }
                        } else if entry.routineID != nil {
                            resourceRow(
                                symbol: "calendar.badge.clock",
                                title: entry.title,
                                subtitle: String(localized: "Routine")
                            ) {
                                model.openRoutine(entry)
                            }
                        }

                        if let session = entry.sessionID {
                            resourceRow(
                                symbol: "bubble.left.and.text.bubble.right",
                                title: String(localized: "Open the run's chat"),
                                subtitle: TaskFeedFormat.bot(entry.bot, roster: workspace.roster)
                            ) {
                                model.openChat(session, profile: profile, title: entry.title)
                            }
                            .accessibilityIdentifier("tasks.openChat")
                        }
                    }
                }
            }
        }
    }

    private func resourceRow(symbol: String, title: String, subtitle: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 12) {
                Image(systemName: symbol)
                    .font(.system(size: 16, weight: .medium))
                    .foregroundStyle(Theme.secondaryText)
                    .frame(width: 38, height: 38)
                    .background(Theme.surfaceRaised, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                VStack(alignment: .leading, spacing: 2) {
                    Text(VisibleText.of(title))
                        .font(.callout.weight(.medium))
                        .foregroundStyle(Theme.primaryText)
                        .lineLimit(1)
                    Text(VisibleText.of(subtitle))
                        .font(.footnote)
                        .foregroundStyle(Theme.secondaryText)
                        .lineLimit(1)
                }
                Spacer(minLength: 8)
                Image(systemName: "chevron.right")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Theme.secondaryText.opacity(0.6))
            }
            .contentShape(Rectangle())
            .frame(minHeight: 44)
        }
        .buttonStyle(.plain)
    }

    // MARK: - Helpers & Content Builders

    private func narrativeSummary(entry: TaskFeedEntry, detail: TaskFeedDetail?) -> String {
        if let asked = entry.asked, !asked.isEmpty {
            return asked
        }
        if let reply = detail?.reply?.trimmingCharacters(in: .whitespacesAndNewlines), !reply.isEmpty {
            return reply
        }
        switch entry.outcome {
        case .sent(let line?): return line
        case .replied(let line): return line
        case .cardDone(let line?): return line
        case .cardDone(nil): return String(localized: "Finished this card.")
        case .note(let line): return line
        case .activity(_, let detail): return detail ?? String(localized: "Working now")
        case .failed(let line): return line.isEmpty ? String(localized: "This run failed before completing.") : line
        case .notSent: return String(localized: "Finished, but couldn't deliver the result.")
        case .stayedQuiet: return String(localized: "Checked in and had nothing new to report.")
        case .working: return String(localized: "Currently working on \(entry.title).")
        case .sent(nil), .none: return wokeLine(entry)
        }
    }

    private func buildSteps(
        entry: TaskFeedEntry,
        todos: [PlanItem],
        liveHelpers: [Helper],
        detail: TaskFeedDetail?
    ) -> [DetailStep] {
        var steps: [DetailStep] = []
        for item in todos {
            let state: DetailStep.State = switch item.status {
            case .completed: .completed
            case .inProgress: .active(.running)
            case .pending: .pending
            case .cancelled: .cancelled
            }
            steps.append(.init(id: "todo:\(item.id)", title: item.content, subtitle: nil, state: state, action: nil))
        }
        for helper in liveHelpers {
            let state: DetailStep.State = helper.status.isLive ? .active(.running) : .completed
            steps.append(.init(id: "live-helper:\(helper.id)", title: helper.goal,
                               subtitle: helper.status.isLive ? String(localized: "Helper running") : String(localized: "Helper finished"),
                               state: state, action: nil))
        }
        if steps.isEmpty {
            let wakeStepTitle: String = switch entry.wake {
            case .routine: String(localized: "Ran routine \(entry.title)")
            case .card: String(localized: "Worked on card \(entry.title)")
            case .helper: String(localized: "Completed helper work for \(entry.title)")
            }
            let wakeState: DetailStep.State = entry.status == .running ? .active(.running) : .completed
            steps.append(.init(id: "wake", title: wakeStepTitle,
                               subtitle: entry.startedAt.map { TaskFeedFormat.when($0, calendar: calendar) },
                               state: wakeState, action: nil))

            let produced = entry.children.filter {
                switch $0.kind {
                case .artifact, .file, .link, .card: return true
                case .output, .helper, .skill: return false
                }
            }
            if !produced.isEmpty {
                let title = produced.count == 1
                    ? String(localized: "Produced \(produced[0].title)")
                    : String(localized: "Produced \(produced.count) resources")
                let names = produced.count > 1 ? produced.prefix(3).map(\.title).joined(separator: ", ") : nil
                steps.append(.init(id: "produced", title: title, subtitle: names, state: .completed, action: nil))
            }

            if let stepLine = conciseOutcomeStep(entry.outcome) {
                let outcomeState: DetailStep.State = switch entry.status {
                case .running: .active(.running)
                case .needsYou: .active(.needsYou)
                case .failed: .active(.failed)
                case .blocked: .active(.blocked)
                case .readyForReview, .idle: .completed
                }
                steps.append(.init(id: "outcome", title: stepLine, subtitle: nil, state: outcomeState, action: nil))
            }
        }
        if let asked = entry.asked, !asked.isEmpty {
            steps.append(.init(
                id: "asked",
                title: String(localized: "Waiting on you: \(asked)"),
                subtitle: String(localized: "Open Needs You to respond"),
                state: .active(.needsYou),
                action: { model.openNeedsYou() }
            ))
        }
        if let skills = detail?.createdSkills, !skills.isEmpty {
            for skill in skills {
                steps.append(.init(id: "skill:\(skill)", title: String(localized: "Learned skill: \(skill)"),
                                   subtitle: String(localized: "Saved to skills"), state: .completed, action: nil))
            }
        }
        return steps
    }

    private func buildUpdates(entry: TaskFeedEntry, detail: TaskFeedDetail?) -> [TimelineUpdate] {
        var items: [TimelineUpdate] = []
        let updateTime = (entry.endedAt ?? entry.startedAt).map { TaskFeedFormat.when($0, calendar: calendar) }
        if let asked = entry.asked, !asked.isEmpty {
            items.append(.init(
                id: "asked",
                title: String(localized: "Asked you: \(asked)"),
                source: String(localized: "Needs You"),
                timestamp: updateTime,
                accent: Theme.warning,
                action: { model.openNeedsYou() }
            ))
        }
        let headerSummary = narrativeSummary(entry: entry, detail: detail)
        if let line = outcomeSubtitle(entry.outcome) {
            let timelineTitle = (line == headerSummary || headerSummary.contains(line))
                ? (conciseOutcomeStep(entry.outcome) ?? line)
                : line
            items.append(.init(
                id: "outcome",
                title: timelineTitle,
                source: TaskFeedFormat.bot(entry.bot, roster: workspace.roster),
                timestamp: updateTime,
                accent: entry.status == .failed ? Theme.danger : nil,
                action: nil
            ))
        }
        if let skills = detail?.createdSkills {
            for skill in skills {
                items.append(.init(
                    id: "skill:\(skill)",
                    title: String(localized: "Made a skill: \(skill)"),
                    source: String(localized: "Skills"),
                    timestamp: updateTime,
                    accent: nil,
                    action: nil
                ))
            }
        }
        if let started = entry.startedAt {
            items.append(.init(
                id: "started",
                title: wokeLine(entry),
                source: TaskFeedFormat.wake(entry.wake),
                timestamp: TaskFeedFormat.when(started, calendar: calendar),
                accent: nil,
                action: nil
            ))
        }
        if entry.card == nil, let next = entry.nextRunAt {
            items.append(.init(
                id: "next",
                title: String(localized: "Runs again \(TaskFeedFormat.when(next, calendar: calendar))"),
                source: String(localized: "Schedule"),
                timestamp: nil,
                accent: nil,
                action: entry.routineID != nil ? { model.openRoutine(entry) } : nil
            ))
        }
        return items
    }

    private func conciseOutcomeStep(_ outcome: TaskFeedEntry.Outcome) -> String? {
        switch outcome {
        case .sent: return String(localized: "Delivered the result")
        case .replied: return String(localized: "Replied in chat")
        case .cardDone: return String(localized: "Completed the card")
        case .note(let line): return line
        case .activity(_, let detail): return detail ?? String(localized: "Working now")
        case .failed(let line): return line.isEmpty ? String(localized: "Run failed") : line
        case .notSent: return String(localized: "Couldn't deliver the result")
        case .stayedQuiet: return String(localized: "Checked in with nothing new")
        case .working: return String(localized: "Working now")
        case .none: return nil
        }
    }

    private func outcomeSubtitle(_ outcome: TaskFeedEntry.Outcome) -> String? {
        switch outcome {
        case .sent(let line?): return line
        case .sent(nil): return String(localized: "Delivered the result")
        case .replied(let line): return line
        case .cardDone(let line?): return line
        case .cardDone(nil): return String(localized: "Finished this card")
        case .note(let line): return line
        case .activity(_, let detail): return detail ?? String(localized: "Working now")
        case .failed(let line): return line.isEmpty ? String(localized: "Run failed") : line
        case .notSent: return String(localized: "Couldn't deliver the result")
        case .stayedQuiet: return String(localized: "Nothing new to report")
        case .working: return String(localized: "Working now")
        case .none: return nil
        }
    }

    private func wokeLine(_ entry: TaskFeedEntry) -> String {
        switch entry.wake {
        case .routine: String(localized: "Woke for routine \(entry.title)")
        case .card: String(localized: "Woke for card \(entry.title)")
        case .helper: String(localized: "Handed to a helper: \(entry.title)")
        }
    }

    private func openProduced(_ child: TaskFeedEntry.Child, entry: TaskFeedEntry, profile: String) {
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

    private func childSymbol(_ kind: TaskFeedEntry.Child.Kind) -> String {
        switch kind {
        case .artifact: "doc.richtext"
        case .file(_, _, .picture): "photo"
        case .file(_, _, .video): "film"
        case .file: "doc.text"
        case .link: "link"
        case .output: "terminal"
        case .helper: "person.2"
        case .card: "rectangle.on.rectangle"
        case .skill: "book.closed"
        }
    }

    private func childSubtitle(_ kind: TaskFeedEntry.Child.Kind) -> String {
        switch kind {
        case .artifact(let format, _, let versions):
            let suffix = versions > 1 ? " · v\(versions)" : ""
            return format.isEmpty ? String(localized: "Artifact\(suffix)") : "\(format.uppercased())\(suffix)"
        case .file(let format, _, .picture):
            return format.isEmpty ? String(localized: "Image") : format.uppercased()
        case .file(let format, _, .video):
            return format.isEmpty ? String(localized: "Video") : format.uppercased()
        case .file(let format, _, nil):
            return format.isEmpty ? String(localized: "File") : String(localized: "File · \(format.uppercased())")
        case .link(let host, _):
            return host.isEmpty ? String(localized: "Link") : host
        case .output:
            return String(localized: "Script output")
        case .helper(_, let isLive):
            return isLive ? String(localized: "Helper running") : String(localized: "Helper chat")
        case .card(_, let column):
            return column.isEmpty ? String(localized: "Board card") : String(localized: "Board card · \(TaskFeedFormat.cardColumn(column))")
        case .skill:
            return String(localized: "Learned skill")
        }
    }
}

/// Subtle sinusoidal hairline separating the step checklist from the updates timeline.
private nonisolated struct TaskDetailWaveDivider: Shape {
    func path(in rect: CGRect) -> Path {
        var path = Path()
        let midY = rect.midY
        let amplitude = min(2.5, rect.height / 2)
        let wavelength: CGFloat = 18
        var x: CGFloat = 0
        path.move(to: CGPoint(x: 0, y: midY))
        while x <= rect.width {
            let angle = (x / wavelength) * .pi * 2
            path.addLine(to: CGPoint(x: x, y: midY + sin(angle) * amplitude))
            x += 2
        }
        return path
    }
}
