import HermesActivityKit
import HermesKit
import HermesPush
import SwiftUI

struct NeedsYouRows: View {
    let app: AppModel
    let windowID: UUID?
    var history = false
    var pendingRows: [LedgerRow]? = nil

    @ViewBuilder var body: some View {
        let feed = app.needsYou
        if let snapshot = feed.snapshot {
            if history {
                let rows = snapshot.recent + feed.earlier.filter { row in !snapshot.recent.contains { $0.id == row.id } }
                if !rows.isEmpty || feed.moreHistory && !(snapshot.sources ?? []).isEmpty {
                    SidebarSectionTitle(title: String(localized: "Earlier"))
                    ForEach(rows) { row in
                        NeedsYouCard(app: app, row: row, windowID: windowID)
                    }
                    if feed.moreHistory {
                        SidebarNavRow(title: "Load Earlier", symbol: "clock") {
                            Task { await feed.loadEarlier(Array(app.workspaces.values)) }
                        }
                        .disabled(feed.loadingHistory)
                    }
                }
            } else {
                ForEach(pendingRows ?? snapshot.open) { row in
                    NeedsYouCard(app: app, row: row, windowID: windowID, pending: true)
                        .task(id: feed.lookupRetries[row.id, default: 0]) { await feed.loadRequestNames(row) }
                }
            }
        } else if !history {
            SkeletonRows(count: 2)
                .modifier(SidebarRowInsets())
        }
    }
}

struct NeedsYouCard: View {
    let app: AppModel
    let row: LedgerRow
    let windowID: UUID?
    var pending = false
    var hubDate: Date?

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.dynamicTypeSize) private var textSize
    @Environment(\.openURL) private var openURL
    @Environment(\.needsYouAnswering) private var answeringTarget
    @Environment(\.sidebarIsCompact) private var isCompact
    @State private var expanded: Bool
    @State private var loadingChildren = false
    @State private var actionCount = 0

    init(app: AppModel, row: LedgerRow, windowID: UUID?, pending: Bool = false, hubDate: Date? = nil) {
        self.app = app
        self.row = row
        self.windowID = windowID
        self.pending = pending
        self.hubDate = hubDate
        // Items that still need attention open expanded so their review block and actions are
        // immediately visible; Earlier cards start collapsed and reveal their status tree on tap.
        _expanded = State(initialValue: pending)
    }

    private var feed: NeedsYouFeed { app.needsYou }

    var body: some View {
        entry(detail: pending ? feed.answerErrors[row.id] : feed.historyReceipt(for: row) ?? historyDetail(row)) {
            actions
        }
        .sensoryFeedback(.selection, trigger: actionCount)
        .onChange(of: pending) { _, isPending in
            expanded = isPending
        }
        .needsYouFollowsFocus($expanded)
    }

    @ViewBuilder
    private var actions: some View {
        let choices = feed.inlineChoices(row)
        if !choices.isEmpty {
            let flagged = feed.requestNames[row.id]?.approval?.smartDenied == true
            if flagged {
                Label("Hermes's safety check flagged this command", systemImage: "exclamationmark.shield")
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(Theme.danger)
            }
            actionLayout {
                if choices.contains(.deny) {
                    ActionTile(symbol: "xmark", title: String(localized: "Reject"),
                               detail: String(localized: "Don't run this command"), style: .danger) {
                        answer(row, with: .deny)
                    }
                    .accessibilityIdentifier("needsYou.deny")
                }
                if choices.contains(.once) {
                    ActionTile(symbol: flagged ? "exclamationmark.triangle.fill" : "checkmark",
                               title: flagged ? String(localized: "Run Once Anyway") : String(localized: "Approve"),
                               detail: String(localized: "Only this command"), style: flagged ? .danger : .primary) {
                        answer(row, with: .once)
                    }
                    .accessibilityIdentifier("needsYou.allow")
                }
            }
            .disabled(feed.answering.contains(row.id))
        }
        if row.kind == "clarify" {
            if feed.nativeClarifications[row.id] != nil {
                ForEach(feed.inlineClarificationChoices(row), id: \.self) { choice in
                    let parts = RequestDock.choiceParts(choice)
                    ChoiceRow(label: parts.label, detail: parts.detail) {
                        actionCount += 1
                        Task { await feed.answerClarification(row, choice: choice, workspaces: Array(app.workspaces.values)) }
                    }
                    .disabled(feed.answering.contains(row.id))
                    .accessibilityIdentifier("needsYou.choice")
                }
            }
            // Where the Composer can take the answer (the compact hub), Answer points it here;
            // elsewhere Type an answer opens the chat, as before.
            if let card = feed.nativeClarifications[row.id], answeringTarget != nil, isCompact {
                // Prototype: typed answers go from the Composer, as in the chat.
                let bot = feed.localWorkspace(for: row, in: app).map { LibraryLine.botName(row.profileID ?? row.profile, workspace: $0) } ?? row.profile
                NeedsYouAnswerButton(ask: NeoAsk(id: "ledger/\(row.requestID)", title: String(localized: "Answering \(bot)"),
                                                 subject: card.question.question, question: card.question.question,
                                                 placeholder: String(localized: "Answer \(bot)"),
                                                 answer: { [app, row] text in
                                                     await app.needsYou.answerClarification(row, text: text, workspaces: Array(app.workspaces.values))
                                                 }, compact: true))
            } else if feed.localWorkspace(for: row, in: app) != nil {
                Button("Type an answer") {
                    actionCount += 1
                    if let conversation = feed.openLocalChat(row, app: app, window: windowID) {
                        Task { await feed.openClarification(row, in: conversation) }
                    }
                }
                .buttonStyle(.borderless)
                .accessibilityIdentifier("needsYou.typeAnswer")
            }
        } else if hubDate == nil, feed.localWorkspace(for: row, in: app) != nil {
            Button("Open Chat") {
                if let conversation = feed.openLocalChat(row, app: app, window: windowID), row.kind == "approval" {
                    Task { await feed.openApproval(row, in: conversation) }
                }
            }
                .buttonStyle(.borderless)
        }
    }

    private var actionLayout: AnyLayout {
        if hubDate != nil, textSize.isAccessibilitySize { AnyLayout(VStackLayout(alignment: .leading, spacing: 8)) }
        else { AnyLayout(HStackLayout(spacing: 8)) }
    }

    private func answer(_ row: LedgerRow, with choice: ApprovalChoice) {
        actionCount += 1
        Task { await app.needsYou.answer(row, choice: choice, workspaces: Array(app.workspaces.values)) }
    }

    private func entry<Actions: View>(
        detail: String?,
        @ViewBuilder actions: () -> Actions
    ) -> some View {
        let workspace = app.needsYou.localWorkspace(for: row, in: app)
        let bot = workspace?.roster?.bot(named: row.profileID ?? row.profile)
        let names = feed.displayNames(for: row)
        let asker = bot?.title ?? names?.bot ?? (row.profileID ?? row.profile)
        let chat = names?.chat ?? row.chatSessionID.flatMap { id in
            workspace?.session(forKey: workspace?.unreadKey(forStoredSession: id) ?? id)?.displayTitle
        }
        let isExpanded = expanded
        let taskFeed = workspace.map { app.taskFeed(for: $0) }
        let children = (!pending && isExpanded) ? (row.chatSessionID.flatMap { taskFeed?.children(forSession: $0) } ?? []) : []
        let summary = VStack(alignment: .leading, spacing: hubDate == nil ? 5 : 8) {
            if hubDate == nil {
                HStack(spacing: 6) {
                    if let bot, let roster = workspace?.roster {
                        BotFace(appearance: roster.appearance(for: bot), size: 22)
                            .accessibilityHidden(true)
                    }
                    Text(VisibleText.of(asker))
                        .font(.subheadline.weight(.semibold))
                    if let label = chat ?? row.chatSessionID.map({ String(localized: "Chat \($0.suffix(6))") }), label != asker {
                        Text("·")
                            .accessibilityHidden(true)
                        Text(VisibleText.of(label))
                            .font(.subheadline)
                            .foregroundStyle(Theme.secondaryText)
                    }
                }
                Text(title(row))
                    .font(.subheadline.weight(.semibold))
                    .accessibilityIdentifier("needsYou.request")
            } else if pending {
                let flagged = names?.approval?.smartDenied == true
                let prompt = names?.clarification?.question.question ?? row.prompt
                NeedsYouTaskHeader(title: headline(row, chat: chat, asker: asker),
                                   symbol: flagged ? "exclamationmark.shield" : (row.kind == "approval" ? "checkmark.shield" : "questionmark.bubble"),
                                   tint: flagged ? Theme.danger : Theme.warning,
                                   kind: row.kind == "approval" ? String(localized: "\(asker) needs your approval") : String(localized: "\(asker) asks"),
                                   since: hubDate) {
                    if let prompt, !prompt.isEmpty,
                       !isExpanded || (row.kind == "approval" && names?.approval?.command == nil) {
                        Text(VisibleText.of(prompt))
                            .font(.subheadline)
                            .foregroundStyle(Theme.secondaryText)
                            .multilineTextAlignment(.leading)
                            .lineLimit(isExpanded ? nil : 2)
                    }
                }
                .accessibilityIdentifier("needsYou.request")
            } else {
                HStack(spacing: 8) {
                    if !pending {
                        TaskFeedStatusIndicator(status: earlierStatus(row))
                    }
                    TagLabel(title: title(row), symbol: row.kind == "approval" ? "exclamationmark.shield" : "questionmark.bubble",
                             style: pending ? .warning : .neutral)
                        .accessibilityIdentifier("needsYou.request")
                }
            }
            if isExpanded, let command = names?.approval?.command {
                if hubDate == nil {
                    Text(VisibleText.of(command))
                        .font(.footnote.monospaced())
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityIdentifier("needsYou.command")
                    if let risk = names?.approval?.description, !risk.isEmpty {
                        Text(VisibleText.of(risk))
                            .font(.footnote)
                            .foregroundStyle(Theme.secondaryText)
                    }
                }
            } else if let prompt = names?.clarification?.question.question ?? row.prompt, !prompt.isEmpty {
                if hubDate == nil || !pending && (!isExpanded || row.kind == "approval") {
                    Text(VisibleText.of(prompt))
                        .font(hubDate == nil ? .footnote : .subheadline.weight(.semibold))
                        .multilineTextAlignment(.leading)
                        .lineLimit(isExpanded && row.kind != "approval" ? nil : 3)
                }
                if isExpanded, row.kind == "approval", hubDate == nil {
                    Text("Open the chat to review the full request.")
                        .font(.footnote)
                        .foregroundStyle(Theme.secondaryText)
                }
            }
            if let detail {
                if hubDate != nil, !pending {
                    Label(detail, systemImage: "checkmark.circle")
                        .font(.footnote.weight(.medium))
                        .foregroundStyle(Theme.secondaryText)
                } else {
                    Text(detail)
                        .font(.footnote)
                        .foregroundStyle(hubDate != nil ? Theme.danger : Theme.secondaryText)
                }
            }
        }
        let card = VStack(alignment: .leading, spacing: 12) {
            Button {
                withAnimation(hubDate != nil && !reduceMotion ? Theme.cardMotion : nil) { expanded.toggle() }
            } label: {
                HStack(alignment: .top, spacing: 8) {
                    summary.frame(maxWidth: .infinity, alignment: .leading)
                    NeedsYouChevron(expanded: isExpanded)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityValue(isExpanded ? String(localized: "Expanded") : String(localized: "Collapsed"))
            .accessibilityHint(
                pending
                    ? (isExpanded ? String(localized: "Hides request actions") : String(localized: "Shows request actions"))
                    : (isExpanded ? String(localized: "Hides produced items") : String(localized: "Shows produced items"))
            )
            .accessibilityIdentifier(pending ? "needsYou.expand" : "needsYou.earlierExpand")
            if isExpanded {
                if pending {
                    if hubDate != nil { reviewBlock(names) }
                    actions()
                } else {
                    if !children.isEmpty, let taskFeed {
                        TaskFeedChildTree(
                            children: Array(children.prefix(4)),
                            overflowCount: max(0, children.count - 4),
                            trunkX: 11,
                            branchWidth: 32,
                            openChild: { child in
                                taskFeed.openChild(child, sessionID: row.chatSessionID,
                                                   profile: row.profileID ?? row.profile,
                                                   title: chat, app: app, windowID: windowID) { openURL($0) }
                            },
                            openMore: {
                                if let session = row.chatSessionID {
                                    if let workspace { app.select(workspace.id, in: windowID) }
                                    taskFeed.openChat(session, profile: row.profileID ?? row.profile, title: chat)
                                }
                            }
                        )
                    } else if !loadingChildren {
                        Text("No produced items")
                            .font(.footnote)
                            .foregroundStyle(Theme.secondaryText)
                    }
                }
            }
            if let hubDate {
                sourceLine(asker: asker, chat: chat, workspace: workspace, date: pending ? nil : hubDate)
            }
        }
        .task(id: !pending && isExpanded) {
            guard !pending, isExpanded, let session = row.chatSessionID, let taskFeed else { return }
            loadingChildren = true
            defer { loadingChildren = false }
            await taskFeed.loadSessionArtifacts(sessionID: session, profile: row.profileID ?? row.profile, title: chat)
        }
        return Group {
            if hubDate != nil {
                card.frame(maxWidth: .infinity, alignment: .leading)
                    .boardCardSurface()
            } else {
                card.padding(12)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Theme.surface, in: RoundedRectangle(cornerRadius: SidebarMetrics.rowRadius))
                    .overlay {
                        RoundedRectangle(cornerRadius: SidebarMetrics.rowRadius)
                            .strokeBorder(Theme.hairline, lineWidth: 1)
                    }
                    .padding(.vertical, 4)
            }
        }
        .listRowInsets(EdgeInsets(top: 0, leading: SidebarMetrics.listInset, bottom: 0, trailing: SidebarMetrics.listInset))
        .listRowSeparator(.hidden)
        .listRowBackground(Color.clear)
    }

    @ViewBuilder
    private func reviewBlock(_ names: NeedsYouFeed.RequestNames?) -> some View {
        if let command = names?.approval?.command {
            CodeBox(text: VisibleText.of(command), risk: names?.approval?.description.map(VisibleText.of), scrolls: false)
                .accessibilityIdentifier("needsYou.command")
        } else if row.kind == "clarify", let question = names?.clarification?.question.question ?? row.prompt {
            Text(VisibleText.of(question))
                .font(.callout)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(12)
                .background(Theme.surfaceRaised, in: RoundedRectangle(cornerRadius: Theme.Radius.code))
        } else if row.kind == "approval" {
            Text("Open the chat to review the full request.")
                .font(.footnote)
                .foregroundStyle(Theme.secondaryText)
        }
    }

    @ViewBuilder
    private func sourceLine(asker: String, chat: String?, workspace: BotWorkspace?, date: Date?) -> some View {
        let gateway = workspace?.bot.name ?? row.gatewayID ?? String(localized: "Gateway")
        let source = [asker, chat == asker ? nil : chat, gateway].compactMap { $0 }.map(VisibleText.of).joined(separator: " · ")
        let label = VStack(alignment: .leading, spacing: 3) {
            Label(source, systemImage: workspace == nil ? "bubble.left" : "arrow.up.right")
            if let date {
                Text(date, format: .dateTime.month(.abbreviated).day().hour().minute())
                    .foregroundStyle(Theme.secondaryText)
            }
        }
        .font(.caption)
        if workspace != nil {
            Button {
                guard let conversation = feed.openLocalChat(row, app: app, window: windowID), pending else { return }
                if row.kind == "approval" { Task { await feed.openApproval(row, in: conversation) } }
                if row.kind == "clarify" { Task { await feed.openClarification(row, in: conversation) } }
            } label: {
                label
                    .foregroundStyle(Theme.link)
            }
            .buttonStyle(.plain)
            .accessibilityIdentifier("needsYou.source")
        } else {
            label.foregroundStyle(Theme.secondaryText)
        }
    }

    /// The card's title: the chat it came from when that has a name of its own, else what it wants.
    private func headline(_ row: LedgerRow, chat: String?, asker: String) -> String {
        if let chat, chat != asker, chat != String(localized: "Bot Chat") { return chat }
        return switch row.kind {
        case "approval": String(localized: "Approve a command")
        case "clarify": String(localized: "Answer a question")
        case "sudo", "secret": String(localized: "Password needed")
        default: String(localized: "Request")
        }
    }

    private func title(_ row: LedgerRow) -> String {
        switch row.kind {
        case "approval": String(localized: "Approval")
        case "clarify": String(localized: "Question")
        case "sudo", "secret": String(localized: "Password needed")
        default: String(localized: "Request")
        }
    }

    private func earlierStatus(_ row: LedgerRow) -> TaskFeedStatus {
        switch row.state {
        case "answered", "settled": .readyForReview
        case "expired", "lost_on_restart": .failed
        default: .idle
        }
    }

    private func historyDetail(_ row: LedgerRow) -> String {
        switch row.state {
        case "answered":
            RequestActivityPresentation.finalLine(row.answeredBy == nil ? .answered : .answeredElsewhere,
                                                  answeredBy: row.answeredBy?.label)
        case "settled": String(localized: "Resolved")
        case "unverified": String(localized: "No longer tracked")
        case "lost_on_restart": String(localized: "Gateway restarted before this was answered")
        case "expired": RequestActivityPresentation.finalLine(.expired, answeredBy: nil)
        default: RequestActivityPresentation.finalLine(.noLongerWaiting, answeredBy: nil)
        }
    }
}
