import HermesKit
import HermesPush
import SwiftUI

/// A Board card waiting for an answer, in the Needs You hub (`docs/neo-requests.md`, Board
/// questions). It reads like the hub's request cards: collapsed to the question, then a typed
/// answer and Reply and Continue, the Board's own words for the same action (`needsInputCard`).
struct NeedsYouBoardCard: View {
    let app: AppModel
    let request: BoardRequest
    var windowID: UUID?

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var expanded = true
    @State private var openedByHand = false
    @State private var answer = ""
    @FocusState private var focused: Bool

    private var feed: NeedsYouBoardFeed { app.needsYouBoard }
    private var sending: Bool { feed.sending.contains(request.id) }
    private var canSend: Bool { !answer.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && !sending }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .top, spacing: 4) {
                Button(action: toggle) {
                    HStack(alignment: .top, spacing: 8) {
                        summary.frame(maxWidth: .infinity, alignment: .leading)
                        Image(systemName: expanded ? "chevron.up" : "chevron.down")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(Theme.secondaryText)
                            .accessibilityHidden(true)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityValue(expanded ? String(localized: "Expanded") : String(localized: "Collapsed"))
                .accessibilityHint(expanded ? String(localized: "Hides the answer field") : String(localized: "Shows the answer field"))
                .accessibilityIdentifier("needsYou.boardExpand")
                NeedsYouOpenChatIcon(app: app, gateway: request.id.gateway, board: request.id.board,
                                     card: request.card, windowID: windowID)
            }
            if expanded {
                NeedsYouCardTree(app: app, gateway: request.id.gateway, board: request.id.board, card: request.card,
                                 projectID: request.card.projectID, windowID: windowID)
                reply
            }
            NeedsYouBoardSource(app: app, request: request, date: nil)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .boardCardSurface()
        .environment(\.needsYouOpenedByHand, openedByHand)
        .onChange(of: expanded) { _, open in if !open { openedByHand = false } }
        .needsYouFollowsFocus($expanded, keepOpen: focused || !answer.isEmpty)
    }

    private func toggle() {
        withAnimation(reduceMotion ? nil : Theme.cardMotion) { expanded.toggle() }
        openedByHand = expanded
    }

    private var summary: some View {
        NeedsYouTaskHeader(title: request.card.title, status: .needsYou, since: request.askedAt) {
            if let badge = BoardCopy.badge(for: .needsYou, checks: nil, now: .now) {
                Text(badge.title)
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(Theme.warning)
            }
            NeedsYouFocusDetail(outside: true) { open in
                Text(VisibleText.of(request.question))
                    .font(.footnote)
                    .foregroundStyle(Theme.secondaryText)
                    .multilineTextAlignment(.leading)
                    .lineLimit(expanded && open ? nil : 3)
                    .fixedSize(horizontal: false, vertical: expanded && open)
            }
            if let error = feed.errors[request.id] {
                Text(error)
                    .font(.footnote)
                    .foregroundStyle(Theme.danger)
            }
        }
        .accessibilityIdentifier("needsYou.boardCard")
    }

    private var reply: some View {
        VStack(alignment: .leading, spacing: 8) {
            TextField(String(localized: "Your answer"), text: $answer, axis: .vertical)
                .focused($focused)
                .font(.body)
                .lineLimit(1...6)
                .padding(.horizontal, 12)
                .padding(.vertical, 10)
                .frame(minHeight: 44)
                .background(Theme.controlFill, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                .textFieldStyle(.plain)
                .accessibilityIdentifier("needsYou.boardAnswer")
            Button {
                send()
            } label: {
                Text(sending ? String(localized: "Sending…") : String(localized: "Reply and Continue"))
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(Theme.inkForeground)
                    .frame(maxWidth: .infinity, minHeight: 44)
                    .background(Theme.ink, in: Capsule())
                    .contentShape(Capsule())
                    .opacity(canSend ? 1 : 0.35)
            }
            .buttonStyle(PressableStyle())
            .disabled(!canSend)
            .accessibilityIdentifier("needsYou.boardReply")
            Text("Your answer is added to the card as a comment, and the card goes back to Ready.")
                .font(.caption)
                .foregroundStyle(Theme.secondaryText)
        }
    }

    private func send() {
        let text = answer
        Task {
            if await feed.answer(request, text: text, workspaces: Array(app.workspaces.values)) {
                answer = ""
                focused = false
            }
        }
    }
}

/// An answer sent from this device, under Earlier: the card, what was sent, and where it went.
struct NeedsYouBoardReceipt: View {
    let app: AppModel
    let receipt: NeedsYouBoardFeed.Receipt
    var windowID: UUID?

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.openURL) private var openURL
    @State private var expanded = false
    @State private var chatOwner: String?

    var body: some View {
        let workspace = app.workspaces[receipt.request.id.gateway]
        let taskFeed = workspace.map { app.taskFeed(for: $0) }
        let ref = TaskFeedEntry.CardRef(board: receipt.request.id.board, id: receipt.request.id.card,
                                        projectID: nil)
        let cardChild = TaskFeedEntry.Child(id: "card:\(ref.board):\(ref.id)",
                                            title: receipt.request.card.title,
                                            kind: .card(ref, column: receipt.request.card.column))
        let sessionChildren = expanded ? (receipt.request.card.sessionID.flatMap { taskFeed?.children(forSession: $0) } ?? []) : []
        let children = [cardChild] + sessionChildren.filter { $0.id != cardChild.id }

        VStack(alignment: .leading, spacing: 8) {
            Button {
                withAnimation(reduceMotion ? nil : Theme.cardMotion) { expanded.toggle() }
            } label: {
                HStack(alignment: .top, spacing: 8) {
                    VStack(alignment: .leading, spacing: 8) {
                        HStack(spacing: 8) {
                            TaskFeedStatusIndicator(status: .readyForReview)
                            TagLabel(title: String(localized: "Resolved"), symbol: "checkmark", style: .neutral)
                        }
                        Text(VisibleText.of(receipt.request.card.title))
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(Theme.secondaryText)
                        Text(VisibleText.of(receipt.request.question))
                            .font(.footnote)
                            .foregroundStyle(Theme.secondaryText)
                            .lineLimit(expanded ? nil : 3)
                        if let answer = receipt.answer {
                            Text("You answered: \(VisibleText.of(answer))")
                                .font(.footnote)
                                .accessibilityIdentifier("needsYou.boardSentAnswer")
                        }
                        Label(receipt.line, systemImage: "checkmark.circle")
                            .font(.footnote.weight(.medium))
                            .foregroundStyle(Theme.secondaryText)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    Image(systemName: expanded ? "chevron.up" : "chevron.down")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(Theme.secondaryText)
                        .accessibilityHidden(true)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityValue(expanded ? String(localized: "Expanded") : String(localized: "Collapsed"))
            .accessibilityIdentifier("needsYou.boardReceiptExpand")
            if expanded, let taskFeed {
                let profile = chatOwner ?? receipt.request.card.assignee
                TaskFeedChildTree(
                    children: Array(children.prefix(4)),
                    overflowCount: max(0, children.count - 4),
                    trunkX: 11,
                    branchWidth: 32,
                    openChild: { child in
                        taskFeed.openChild(child, sessionID: receipt.request.card.sessionID,
                                           profile: profile, title: receipt.request.card.title,
                                           app: app, windowID: windowID) { openURL($0) }
                    },
                    openMore: {
                        if let workspace { app.select(workspace.id, in: windowID) }
                        taskFeed.openCard(ref)
                    }
                )
            }
            NeedsYouBoardSource(app: app, request: receipt.request, date: receipt.date)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .boardCardSurface()
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("needsYou.boardReceipt")
        .task(id: expanded) {
            guard expanded, let session = receipt.request.card.sessionID, let taskFeed else { return }
            let resolvedOwner = await workspace?.cardChatOwner(receipt.request.card, board: receipt.request.id.board)
            chatOwner = resolvedOwner
            await taskFeed.loadSessionArtifacts(sessionID: session,
                                                profile: resolvedOwner ?? receipt.request.card.assignee,
                                                title: receipt.request.card.title)
        }
    }
}

/// Who asked, on which board and gateway, and when.
struct NeedsYouBoardSource: View {
    let app: AppModel
    let gateway: UUID
    let card: BoardCard
    let boardName: String
    let date: Date?

    init(app: AppModel, gateway: UUID, card: BoardCard, boardName: String, date: Date?) {
        self.app = app
        self.gateway = gateway
        self.card = card
        self.boardName = boardName
        self.date = date
    }

    init(app: AppModel, request: BoardRequest, date: Date?) {
        self.init(app: app, gateway: request.id.gateway, card: request.card,
                  boardName: request.boardName ?? request.id.board, date: date)
    }

    var body: some View {
        let workspace = app.workspaces[gateway]
        let asker = card.assignee.map { workspace?.roster?.bot(named: $0)?.title ?? $0 } ?? String(localized: "Hermes")
        let board = boardName
        let source = [asker, board, workspace?.bot.name].compactMap { $0 }.map(VisibleText.of).joined(separator: " · ")
        VStack(alignment: .leading, spacing: 3) {
            Label(source, systemImage: "rectangle.stack")
            if let date {
                Text(date, format: .dateTime.month(.abbreviated).day().hour().minute())
            }
        }
        .font(.caption)
        .foregroundStyle(Theme.secondaryText)
    }
}
