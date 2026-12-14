import HermesKit
import HermesPush
import SwiftUI

/// A stopped or Triage card in the Needs You hub (`docs/neo-requests.md`, Stopped and Triage
/// cards). Nobody asked a question, so there is no answer field: a stopped card offers the
/// Board's own Retry and Mark Done, and every card opens on its Board and in its chat.
struct NeedsYouBoardFollowUpCard: View {
    let app: AppModel
    let followUp: BoardFollowUp
    var windowID: UUID?

    private var feed: NeedsYouBoardFeed { app.needsYouBoard }
    private var moving: Bool { feed.sending.contains(followUp.id) }
    private var workspace: BotWorkspace? { app.workspaces[followUp.id.gateway] }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            VStack(alignment: .leading, spacing: 8) {
                let badge = BoardCopy.badge(for: followUp.kind)
                TagLabel(title: badge.title, symbol: badge.symbol, style: badge.style)
                Text(VisibleText.of(followUp.card.title))
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(Theme.primaryText)
                    .multilineTextAlignment(.leading)
                    .accessibilityIdentifier("needsYou.boardFollowUpTitle")
                if let detail = followUp.detail {
                    Text(VisibleText.of(detail))
                        .font(.footnote)
                        .foregroundStyle(Theme.secondaryText)
                        .multilineTextAlignment(.leading)
                        .lineLimit(3)
                }
                if let error = feed.errors[followUp.id] {
                    Text(error)
                        .font(.footnote)
                        .foregroundStyle(Theme.danger)
                }
            }
            actions
            NeedsYouBoardSource(app: app, gateway: followUp.id.gateway, card: followUp.card,
                                boardName: followUp.boardName ?? followUp.id.board, date: followUp.since)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .boardCardSurface()
    }

    private var actions: some View {
        HStack(spacing: 16) {
            if followUp.canRetry {
                Button("Retry", systemImage: "arrow.clockwise") { move(to: "ready") }
                    .accessibilityIdentifier("needsYou.boardRetry")
            }
            if followUp.canMarkDone {
                Button("Mark Done", systemImage: "checkmark") { move(to: "done") }
                    .accessibilityIdentifier("needsYou.boardMarkDone")
            }
            if let workspace {
                Button("Open Card", systemImage: "rectangle.stack") {
                    app.select(workspace.id, in: windowID)
                    workspace.openCard(followUp.card.id, board: followUp.id.board, projectID: followUp.projectID)
                }
                .accessibilityIdentifier("needsYou.boardOpenCard")
                if followUp.card.sessionID != nil {
                    Button("Open Chat", systemImage: "bubble.left") {
                        app.select(workspace.id, in: windowID)
                        workspace.openCardChat(followUp.card, board: followUp.id.board)
                    }
                    .accessibilityIdentifier("needsYou.boardOpenChat")
                }
            }
        }
        .buttonStyle(.borderless)
        .font(.subheadline)
        .disabled(moving)
    }

    private func move(to column: String) {
        Task { await feed.move(followUp, to: column, workspaces: Array(app.workspaces.values)) }
    }
}
