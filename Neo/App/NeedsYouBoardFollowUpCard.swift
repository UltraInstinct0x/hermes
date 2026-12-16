import HermesKit
import HermesPush
import SwiftUI

/// A stopped or Triage card in the Needs You hub (`docs/neo-requests.md`, Stopped and Triage
/// cards), drawn like its Tasks row: the status glyph, title and age, the outcome line, the failure
/// or summary, and the tree of what its run made. Nobody asked a question, so there is no answer
/// field: a stopped card offers the Board's own Retry and Mark Done, and every card opens on its
/// Board and in its chat.
struct NeedsYouBoardFollowUpCard: View {
    let app: AppModel
    let followUp: BoardFollowUp
    var windowID: UUID?

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var expanded = true
    @State private var openedByHand = false

    private var feed: NeedsYouBoardFeed { app.needsYouBoard }
    private var moving: Bool { feed.sending.contains(followUp.id) }
    private var entry: TaskFeedEntry? {
        TaskFeedBuilder.entry(for: followUp.card, board: followUp.id.board, projectID: followUp.projectID)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .top, spacing: 0) {
                Button(action: toggle) {
                    summary
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.trailing, 4)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityValue(expanded ? String(localized: "Expanded") : String(localized: "Collapsed"))
                .accessibilityHint(expanded ? String(localized: "Hides the card's details") : String(localized: "Shows the card's details"))
                .accessibilityIdentifier("needsYou.boardFollowUpExpand")
                NeedsYouOpenChatIcon(app: app, gateway: followUp.id.gateway, board: followUp.id.board,
                                     card: followUp.card, windowID: windowID)
                NeedsYouChevron(expanded: expanded, toggle: toggle)
            }
            if expanded {
                NeedsYouCardTree(app: app, gateway: followUp.id.gateway, board: followUp.id.board, card: followUp.card,
                                 projectID: followUp.projectID, windowID: windowID)
            }
            if followUp.canRetry || followUp.canMarkDone {
                HStack(spacing: 8) { moves }
                    .controlSize(.regular)
                    .disabled(moving)
            }
            if expanded {
                NeedsYouBoardSource(app: app, gateway: followUp.id.gateway, card: followUp.card,
                                    boardName: followUp.boardName ?? followUp.id.board, date: nil)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .boardCardSurface()
        .environment(\.needsYouOpenedByHand, openedByHand)
        .onChange(of: expanded) { _, open in if !open { openedByHand = false } }
        .needsYouFollowsFocus($expanded, keepOpen: moving)
    }

    private func toggle() {
        withAnimation(reduceMotion ? nil : Theme.cardMotion) { expanded.toggle() }
        openedByHand = expanded
    }

    private var summary: some View {
        NeedsYouTaskHeader(title: followUp.card.title, status: entry?.status ?? .blocked,
                           tint: followUp.kind == .review ? Theme.warning : Theme.danger,
                           kind: entry == nil ? stoppedKind : nil, since: followUp.since) {
            if let entry {
                NeedsYouFocusDetail { open in
                    TaskFeedOutcomeLine(outcome: entry.outcome, status: entry.status, lineLimit: expanded && open ? nil : 2)
                }
            }
            if let detail = followUp.detail {
                NeedsYouFocusDetail(outside: true) { open in
                    Text(VisibleText.of(detail))
                        .font(.footnote)
                        .foregroundStyle(Theme.secondaryText)
                        .multilineTextAlignment(.leading)
                        .lineLimit(expanded && open ? nil : 1)
                        .fixedSize(horizontal: false, vertical: expanded && open)
                }
            }
            if let error = feed.errors[followUp.id] {
                Text(error)
                    .font(.footnote)
                    .foregroundStyle(Theme.danger)
            }
        }
        .accessibilityIdentifier("needsYou.boardFollowUpTitle")
    }

    /// The Board's own moves, sharing the card's width. Opening the card is the tree's first row,
    /// and its chat the icon beside the title.
    @ViewBuilder private var moves: some View {
        if followUp.canRetry && followUp.kind != .review {
            Button { move(to: "ready") } label: {
                Label("Retry", systemImage: "arrow.clockwise").frame(maxWidth: .infinity)
            }
            .inkFilledButton()
            .accessibilityIdentifier("needsYou.boardRetry")
        }
        if followUp.kind == .review {
            if followUp.canMarkDone {
                Button { move(to: "done") } label: {
                    Label("Approve", systemImage: "checkmark.seal").frame(maxWidth: .infinity)
                }
                .inkFilledButton()
                .accessibilityIdentifier("needsYou.boardApprove")
            }
        } else if followUp.canMarkDone {
            Button { move(to: "done") } label: {
                Label("Mark Done", systemImage: "checkmark").frame(maxWidth: .infinity)
            }
            .cardButton()
            .accessibilityIdentifier("needsYou.boardMarkDone")
        }
    }

    private var stoppedKind: String {
        switch followUp.kind {
        case .stopped(let tries?): String(localized: "Stopped after \(tries) tries")
        case .stopped(nil): String(localized: "Stopped")
        case .triage: String(localized: "Triage")
        case .review: String(localized: "Waiting for your approval")
        }
    }

    private func move(to column: String) {
        Task { await feed.move(followUp, to: column, workspaces: Array(app.workspaces.values)) }
    }
}

/// The top of everything that waits on the person, the same on Home and in Needs You (prototype):
/// the kind's glyph (or a run's status) in its own column, the title with how long it has waited,
/// who asks in the kind's colour, then whatever the card says below it.
struct NeedsYouTaskHeader<Detail: View>: View {
    let title: String
    var status: TaskFeedStatus?
    var symbol: String?
    var tint: Color = Theme.warning
    var kind: String?
    let since: Date?
    @ViewBuilder let detail: Detail

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            if let symbol {
                Image(systemName: symbol)
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(tint)
                    .frame(width: 22)
                    .padding(.top, 2)
                    .accessibilityHidden(true)
            } else {
                TaskFeedStatusIndicator(status: status ?? .needsYou)
                    .padding(.top, 1)
            }
            VStack(alignment: .leading, spacing: 3) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(VisibleText.of(title))
                        .font(.headline)
                        .foregroundStyle(Theme.primaryText)
                        .multilineTextAlignment(.leading)
                        .lineLimit(2)
                    Spacer(minLength: 8)
                    if let since {
                        TimelineView(.everyMinute) { context in
                            Text(BoardCopy.ago(since, now: context.date))
                                .font(.footnote.monospacedDigit())
                                .foregroundStyle(context.date.timeIntervalSince(since) > 3600 ? Theme.warning : Theme.secondaryText)
                        }
                    }
                }
                if let kind {
                    Text(VisibleText.of(kind))
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(tint)
                }
                detail
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

/// What a Needs You card's run made, as its Tasks row shows it (`docs/neo-tasks.md` §1a): the card
/// itself, then the artifacts, files, helpers and cards from the chat behind it, read once the card
/// shows.
struct NeedsYouCardTree: View {
    let app: AppModel
    let gateway: UUID
    let board: String
    let card: BoardCard
    let projectID: String?
    var windowID: UUID?

    @Environment(\.openURL) private var openURL
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var chatOwner: String?
    @State private var showsAll = false

    private static let maxInline = 3

    var body: some View {
        let workspace = app.workspaces[gateway]
        let taskFeed = workspace.map { app.taskFeed(for: $0) }
        let ref = TaskFeedEntry.CardRef(board: board, id: card.id, projectID: projectID)
        let cardChild = TaskFeedEntry.Child(id: "card:\(board):\(card.id)", title: card.title,
                                            kind: .card(ref, column: card.column))
        let sessionChildren = card.sessionID.flatMap { taskFeed?.children(forSession: $0) } ?? []
        let children = [cardChild] + sessionChildren.filter { $0.id != cardChild.id }
        let shown = showsAll ? children.count : Self.maxInline
        if let taskFeed {
            TaskFeedChildTree(
                children: Array(children.prefix(shown)),
                overflowCount: max(0, children.count - shown),
                trunkX: 11,
                branchWidth: 34,
                followsFocus: true,
                openChild: { child in
                    taskFeed.openChild(child, sessionID: card.sessionID, profile: chatOwner ?? card.assignee,
                                       title: card.title, app: app, windowID: windowID) { openURL($0) }
                },
                // The first row already opens the card, so "+N more" lists the rest here.
                openMore: {
                    withAnimation(reduceMotion ? nil : Theme.cardMotion) { showsAll = true }
                }
            )
            .task(id: card.sessionID) {
                guard let session = card.sessionID else { return }
                let owner = await workspace?.cardChatOwner(card, board: board)
                chatOwner = owner
                await taskFeed.loadSessionArtifacts(sessionID: session, profile: owner ?? card.assignee,
                                                    title: card.title)
            }
        }
    }
}

/// A card's chat, as an icon beside its title: opened in the profile that made the card
/// (`BoardCardChatOwner`). Nothing when the card came from no chat.
/// The open and close chevron at a Needs You card's top right: last, after Open Chat, and the same
/// size, so the two line up.
struct NeedsYouChevron: View {
    let expanded: Bool
    /// Nil inside a button that already toggles the card.
    var toggle: (() -> Void)?

    var body: some View {
        if let toggle {
            Button(action: toggle) { glyph }
                .buttonStyle(.plain)
                .accessibilityHidden(true)
        } else {
            glyph
        }
    }

    private var glyph: some View {
        Image(systemName: expanded ? "chevron.up" : "chevron.down")
            .font(.caption.weight(.semibold))
            .foregroundStyle(Theme.secondaryText)
            .frame(width: 32, height: 32)
            .padding(.top, -6)
            .contentShape(Rectangle())
            .accessibilityHidden(true)
    }
}

struct NeedsYouOpenChatIcon: View {
    let app: AppModel
    let gateway: UUID
    let board: String
    let card: BoardCard
    var windowID: UUID?

    var body: some View {
        if card.sessionID != nil, let workspace = app.workspaces[gateway] {
            Button {
                app.select(workspace.id, in: windowID)
                workspace.openCardChat(card, board: board)
            } label: {
                Image(systemName: "bubble.left")
                    .foregroundStyle(Theme.secondaryText)
            }
            .buttonStyle(IconButtonStyle(size: 32))
            .padding(.top, -6)
            .help("Open Chat")
            .accessibilityLabel("Open Chat")
            .accessibilityIdentifier("needsYou.boardOpenChat")
        }
    }
}
