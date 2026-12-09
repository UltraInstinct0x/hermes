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
    @State private var expanded = false
    @State private var answer = ""
    @FocusState private var focused: Bool

    private var feed: NeedsYouBoardFeed { app.needsYouBoard }
    private var sending: Bool { feed.sending.contains(request.id) }
    private var canSend: Bool { !answer.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && !sending }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Button {
                withAnimation(reduceMotion ? nil : Theme.cardMotion) { expanded.toggle() }
            } label: {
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
            if expanded { reply }
            NeedsYouBoardSource(app: app, request: request, date: request.askedAt)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Theme.surface, in: RoundedRectangle(cornerRadius: Theme.Radius.card))
        .overlay {
            RoundedRectangle(cornerRadius: Theme.Radius.card).strokeBorder(Theme.hairline, lineWidth: 1)
        }
        .padding(.vertical, 4)
    }

    private var summary: some View {
        VStack(alignment: .leading, spacing: 5) {
            Label(VisibleText.of(request.card.title), systemImage: "rectangle.stack")
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(Theme.primaryText)
                .accessibilityIdentifier("needsYou.boardCard")
            Text(VisibleText.of(request.question))
                .font(.footnote)
                .lineLimit(expanded ? nil : 3)
                .fixedSize(horizontal: false, vertical: expanded)
            if let error = feed.errors[request.id] {
                Text(error)
                    .font(.footnote)
                    .foregroundStyle(Theme.danger)
            }
        }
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
            if request.card.sessionID != nil, let workspace = app.workspaces[request.id.gateway] {
                // The chat the card came from, in the profile that made it (`BoardCardChatOwner`).
                Button("Open Chat", systemImage: "bubble.left") {
                    app.select(workspace.id, in: windowID)
                    workspace.openCardChat(request.card, board: request.id.board)
                }
                .buttonStyle(.borderless)
                .font(.subheadline)
                .accessibilityIdentifier("needsYou.boardOpenChat")
            }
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

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            Label(VisibleText.of(receipt.request.card.title), systemImage: "rectangle.stack")
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(Theme.secondaryText)
            Text(VisibleText.of(receipt.request.question))
                .font(.footnote)
                .lineLimit(3)
            if let answer = receipt.answer {
                Text("You answered: \(VisibleText.of(answer))")
                    .font(.footnote)
                    .accessibilityIdentifier("needsYou.boardSentAnswer")
            }
            Label(receipt.line, systemImage: "checkmark.circle")
                .font(.footnote.weight(.medium))
                .foregroundStyle(Theme.secondaryText)
            NeedsYouBoardSource(app: app, request: receipt.request, date: receipt.date)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Theme.surface, in: RoundedRectangle(cornerRadius: Theme.Radius.card))
        .overlay {
            RoundedRectangle(cornerRadius: Theme.Radius.card).strokeBorder(Theme.hairline, lineWidth: 1)
        }
        .padding(.vertical, 4)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("needsYou.boardReceipt")
    }
}

/// Who asked, on which board and gateway, and when.
private struct NeedsYouBoardSource: View {
    let app: AppModel
    let request: BoardRequest
    let date: Date?

    var body: some View {
        let workspace = app.workspaces[request.id.gateway]
        let asker = request.card.assignee.map { workspace?.roster?.bot(named: $0)?.title ?? $0 } ?? String(localized: "Hermes")
        let board = request.boardName ?? request.id.board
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
