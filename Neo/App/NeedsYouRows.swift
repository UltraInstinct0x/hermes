import HermesActivityKit
import HermesKit
import HermesPush
import SwiftUI

struct NeedsYouRows: View {
    let app: AppModel
    let windowID: UUID?
    var history = false
    var pendingRows: [LedgerRow]? = nil

    @State private var expanded: Set<LedgerRow.ID> = []

    @ViewBuilder var body: some View {
        let feed = app.needsYou
        if let snapshot = feed.snapshot {
            if !history {
                ForEach(pendingRows ?? snapshot.open) { row in
                    let choices = feed.inlineChoices(row)
                    entry(row, detail: feed.receipts[row.id], expandable: true) {
                        if !choices.isEmpty {
                            let flagged = feed.requestNames[row.id]?.approval?.smartDenied == true
                            if flagged {
                                Label("Hermes's safety check flagged this command", systemImage: "exclamationmark.shield")
                                    .font(.footnote.weight(.semibold))
                                    .foregroundStyle(Theme.danger)
                            }
                            HStack(spacing: 8) {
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
                                        Task { await feed.answerClarification(row, choice: choice, workspaces: Array(app.workspaces.values)) }
                                    }
                                    .disabled(feed.answering.contains(row.id))
                                    .accessibilityIdentifier("needsYou.choice")
                                }
                            }
                            if feed.localWorkspace(for: row, in: app) != nil {
                                Button("Type an answer") {
                                    if let conversation = feed.openLocalChat(row, app: app, window: windowID) {
                                        Task { await feed.openClarification(row, in: conversation) }
                                    }
                                }
                                .buttonStyle(.borderless)
                                .accessibilityIdentifier("needsYou.typeAnswer")
                            }
                        } else if feed.localWorkspace(for: row, in: app) != nil {
                            Button("Open Chat") {
                                if let conversation = feed.openLocalChat(row, app: app, window: windowID), row.kind == "approval" {
                                    Task { await feed.openApproval(row, in: conversation) }
                                }
                            }
                                .buttonStyle(.borderless)
                        }
                    }
                    .task(id: feed.lookupRetries[row.id, default: 0]) { await feed.loadRequestNames(row) }
                }
            }
            let rows = snapshot.recent + feed.earlier.filter { row in !snapshot.recent.contains { $0.id == row.id } }
            if history, !rows.isEmpty || feed.moreHistory && !(snapshot.sources ?? []).isEmpty {
                SidebarSectionTitle(title: String(localized: "Earlier"))
                ForEach(rows) { row in
                    entry(row, detail: feed.receipts[row.id] ?? historyDetail(row)) { EmptyView() }
                }
                if feed.moreHistory {
                    SidebarNavRow(title: "Load Earlier", symbol: "clock") {
                        Task { await feed.loadEarlier(Array(app.workspaces.values)) }
                    }
                    .disabled(feed.loadingHistory)
                }
            }
        } else if !history {
            SkeletonRows(count: 2)
                .modifier(SidebarRowInsets())
        }
    }

    private func answer(_ row: LedgerRow, with choice: ApprovalChoice) {
        Task { await app.needsYou.answer(row, choice: choice, workspaces: Array(app.workspaces.values)) }
    }

    private func entry<Actions: View>(
        _ row: LedgerRow, detail: String?, expandable: Bool = false,
        @ViewBuilder actions: () -> Actions
    ) -> some View {
        let workspace = app.needsYou.localWorkspace(for: row, in: app)
        let bot = workspace?.roster?.bot(named: row.profileID ?? row.profile)
        let names = app.needsYou.requestNames[row.id]
        let asker = bot?.title ?? names?.bot ?? (row.profileID ?? row.profile)
        let chat = names?.chat ?? row.sessionID.flatMap { id in
            workspace?.session(forKey: workspace?.unreadKey(forStoredSession: id) ?? id)?.displayTitle
        }
        let isExpanded = expanded.contains(row.id)
        let summary = VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 6) {
                if let bot, let roster = workspace?.roster {
                    BotFace(appearance: roster.appearance(for: bot), size: 22)
                        .accessibilityHidden(true)
                }
                Text(VisibleText.of(asker))
                    .font(.subheadline.weight(.semibold))
                if let label = chat ?? row.sessionID.map({ String(localized: "Chat \($0.suffix(6))") }), label != asker {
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
            if isExpanded, let command = names?.approval?.command {
                Text(VisibleText.of(command))
                    .font(.footnote.monospaced())
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("needsYou.command")
                if let risk = names?.approval?.description, !risk.isEmpty {
                    Text(VisibleText.of(risk))
                        .font(.footnote)
                        .foregroundStyle(Theme.secondaryText)
                }
            } else if let prompt = names?.clarification?.question.question ?? row.prompt, !prompt.isEmpty {
                Text(VisibleText.of(prompt))
                    .font(.footnote)
                    .lineLimit(isExpanded && row.kind != "approval" ? nil : 3)
                if isExpanded, row.kind == "approval" {
                    Text("Open the chat to review the full request.")
                        .font(.footnote)
                        .foregroundStyle(Theme.secondaryText)
                }
            }
            if let detail {
                Text(detail)
                    .font(.footnote)
                    .foregroundStyle(Theme.secondaryText)
            }
        }
        return VStack(alignment: .leading, spacing: 12) {
            if expandable {
                Button {
                    if isExpanded { expanded.remove(row.id) } else { expanded.insert(row.id) }
                } label: {
                    HStack(alignment: .top, spacing: 8) {
                        summary.frame(maxWidth: .infinity, alignment: .leading)
                        Image(systemName: isExpanded ? "chevron.up" : "chevron.down")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(Theme.secondaryText)
                            .accessibilityHidden(true)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityValue(isExpanded ? String(localized: "Expanded") : String(localized: "Collapsed"))
                .accessibilityHint(isExpanded ? String(localized: "Hides request actions") : String(localized: "Shows request actions"))
                .accessibilityIdentifier("needsYou.expand")
                if isExpanded { actions() }
            } else {
                summary
                actions()
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Theme.surface, in: RoundedRectangle(cornerRadius: SidebarMetrics.rowRadius, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: SidebarMetrics.rowRadius, style: .continuous)
                .strokeBorder(Theme.hairline, lineWidth: 1)
        }
        .padding(.vertical, 4)
        .listRowInsets(EdgeInsets(top: 0, leading: SidebarMetrics.listInset, bottom: 0, trailing: SidebarMetrics.listInset))
        .listRowSeparator(.hidden)
        .listRowBackground(Color.clear)
    }

    private func title(_ row: LedgerRow) -> String {
        switch row.kind {
        case "approval": String(localized: "Approval")
        case "clarify": String(localized: "Question")
        case "sudo", "secret": String(localized: "Password needed")
        default: String(localized: "Request")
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
