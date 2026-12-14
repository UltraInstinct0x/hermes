import HermesKit
import HermesPush
import SwiftUI

/// A widget question waiting for an answer, in the Needs You hub (`docs/neo-requests.md`, Widget
/// questions). It reads like the hub's question cards: collapsed to the Bot, the chat and the
/// question, then the option rows and Type an answer, or Open Chat for what's answered on the
/// widget's own card (an approval, a form, a private widget, a multi-select).
struct NeedsYouWidgetCard: View {
    let app: AppModel
    let request: WidgetRequest
    var windowID: UUID?

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var expanded = false
    @State private var actionCount = 0

    private var feed: NeedsYouWidgetFeed { app.needsYouWidgets }
    private var sending: Bool { feed.sending.contains(request.id) }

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
            .accessibilityHint(expanded ? String(localized: "Hides request actions") : String(localized: "Shows request actions"))
            .accessibilityIdentifier("needsYou.widgetExpand")
            if expanded { actions }
            NeedsYouWidgetSource(app: app, request: request, date: request.createdAt, windowID: windowID)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .boardCardSurface()
        .sensoryFeedback(.selection, trigger: actionCount)
    }

    private var summary: some View {
        VStack(alignment: .leading, spacing: 8) {
            TagLabel(title: NeedsYouWidgetSource.kind(request), symbol: NeedsYouWidgetSource.symbol(request), style: .warning)
            Text(VisibleText.of(request.title ?? String(localized: "Private request")))
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(Theme.primaryText)
                .multilineTextAlignment(.leading)
                .accessibilityIdentifier("needsYou.widget")
            if let question = request.question {
                Text(VisibleText.of(question))
                    .font(.footnote)
                    .foregroundStyle(Theme.secondaryText)
                    .multilineTextAlignment(.leading)
                    .lineLimit(expanded ? nil : 3)
                    .fixedSize(horizontal: false, vertical: expanded)
            }
            if let error = feed.errors[request.id] {
                Text(error)
                    .font(.footnote)
                    .foregroundStyle(Theme.danger)
            }
        }
    }

    @ViewBuilder
    private var actions: some View {
        switch request.answering {
        case .inline:
            VStack(alignment: .leading, spacing: 8) {
                ForEach(Array(request.options.enumerated()), id: \.offset) { index, label in
                    ChoiceRow(label: VisibleText.of(label), detail: request.details[index].map(VisibleText.of)) {
                        actionCount += 1
                        Task { await feed.answer(request, option: index, app: app) }
                    }
                    .disabled(sending)
                    .accessibilityIdentifier("needsYou.widgetChoice")
                }
                Button("Type an answer") {
                    actionCount += 1
                    feed.openChat(request, app: app, window: windowID)
                }
                .buttonStyle(.borderless)
                .accessibilityIdentifier("needsYou.widgetTypeAnswer")
            }
        case .inChat:
            VStack(alignment: .leading, spacing: 8) {
                Text(inChatLine)
                    .font(.footnote)
                    .foregroundStyle(Theme.secondaryText)
                Button("Open Chat", systemImage: "bubble.left") {
                    actionCount += 1
                    feed.openChat(request, app: app, window: windowID)
                }
                .buttonStyle(.borderless)
                .font(.subheadline)
                .disabled(request.sessionID == nil)
                .accessibilityIdentifier("needsYou.widgetOpenChat")
            }
        }
    }

    private var inChatLine: String {
        if request.requiresSignature { return String(localized: "Answer it in the chat, with Face ID.") }
        if !WidgetRequest.appPlatforms.contains(request.platform ?? "") {
            return String(localized: "Answer it where it was asked.")
        }
        return String(localized: "Answer it on its card in the chat.")
    }
}

/// A question answered or resolved, under Earlier: the question, what was sent, and how it ended.
struct NeedsYouWidgetReceipt: View {
    let app: AppModel
    let receipt: NeedsYouWidgetFeed.Receipt
    var windowID: UUID?

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            TagLabel(title: NeedsYouWidgetSource.kind(receipt.request), symbol: "checkmark", style: .neutral)
            Text(VisibleText.of(receipt.request.title ?? String(localized: "Private request")))
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(Theme.secondaryText)
            if let question = receipt.request.question {
                Text(VisibleText.of(question))
                    .font(.footnote)
                    .foregroundStyle(Theme.secondaryText)
                    .lineLimit(3)
            }
            if let answer = receipt.answer {
                Text("You answered: \(VisibleText.of(answer))")
                    .font(.footnote)
                    .accessibilityIdentifier("needsYou.widgetSentAnswer")
            }
            Label(receipt.line, systemImage: "checkmark.circle")
                .font(.footnote.weight(.medium))
                .foregroundStyle(Theme.secondaryText)
            NeedsYouWidgetSource(app: app, request: receipt.request, date: receipt.date, windowID: windowID)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .boardCardSurface()
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("needsYou.widgetReceipt")
    }
}

/// Who asked, in which chat and on which gateway, and when; a tap opens the chat.
private struct NeedsYouWidgetSource: View {
    let app: AppModel
    let request: WidgetRequest
    let date: Date
    var windowID: UUID?

    var body: some View {
        let workspace = app.workspaces[request.id.gateway]
        let roster = workspace?.roster
        let bot = roster?.bot(named: request.profile ?? "default")
        let asker = bot?.title ?? request.botName ?? request.profile ?? String(localized: "Hermes")
        let botChat = request.sessionID.flatMap { id in
            bot?.canonicalSession.map { $0.id == id || $0.resolvedID == id }
        } == true
        let chat: String? = botChat ? String(localized: "Bot Chat") : request.sessionID.flatMap { id in
            workspace?.session(forKey: workspace?.unreadKey(forStoredSession: id) ?? id)?.displayTitle
        }
        let source = [asker, chat, workspace?.bot.name].compactMap { $0 }.map(VisibleText.of).joined(separator: " · ")
        Button {
            app.needsYouWidgets.openChat(request, app: app, window: windowID)
        } label: {
            VStack(alignment: .leading, spacing: 3) {
                Label(source, systemImage: "arrow.up.right")
                    .foregroundStyle(Theme.link)
                Text(date, format: .dateTime.month(.abbreviated).day().hour().minute())
                    .foregroundStyle(Theme.secondaryText)
            }
            .font(.caption)
        }
        .buttonStyle(.plain)
        .disabled(request.sessionID == nil || workspace == nil)
        .accessibilityIdentifier("needsYou.widgetSource")
    }

    static func kind(_ request: WidgetRequest) -> String {
        switch request.type {
        case "approval": String(localized: "Approval")
        case "form": String(localized: "Form")
        default: String(localized: "Question")
        }
    }

    static func symbol(_ request: WidgetRequest) -> String {
        request.type == "approval" ? "exclamationmark.shield" : "questionmark.bubble"
    }
}
