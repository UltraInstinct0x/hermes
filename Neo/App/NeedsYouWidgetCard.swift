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
    @State private var expanded = true
    @State private var openedByHand = false
    @State private var actionCount = 0

    private var feed: NeedsYouWidgetFeed { app.needsYouWidgets }
    private var sending: Bool { feed.sending.contains(request.id) }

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
                .accessibilityHint(expanded ? String(localized: "Hides request actions") : String(localized: "Shows request actions"))
                .accessibilityIdentifier("needsYou.widgetExpand")
                NeedsYouChevron(expanded: expanded, toggle: toggle)
            }
            if expanded { actions }
            NeedsYouWidgetSource(app: app, request: request, date: nil, windowID: windowID)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .boardCardSurface()
        .environment(\.needsYouOpenedByHand, openedByHand)
        .onChange(of: expanded) { _, open in if !open { openedByHand = false } }
        .sensoryFeedback(.selection, trigger: actionCount)
        .needsYouFollowsFocus($expanded, keepOpen: sending)
    }

    private func toggle() {
        withAnimation(reduceMotion ? nil : Theme.cardMotion) { expanded.toggle() }
        openedByHand = expanded
    }

    private var summary: some View {
        VStack(alignment: .leading, spacing: 8) {
            NeedsYouTaskHeader(title: request.title ?? String(localized: "Private request"),
                               symbol: NeedsYouWidgetSource.symbol(request),
                               kind: NeedsYouWidgetSource.asks(request, app: app), since: request.createdAt) {
                EmptyView()
            }
            .accessibilityIdentifier("needsYou.widget")
            if let question = request.question {
                NeedsYouFocusDetail(outside: true) { open in
                    Text(VisibleText.of(question))
                        .font(.footnote)
                        .foregroundStyle(Theme.secondaryText)
                        .multilineTextAlignment(.leading)
                        .lineLimit(expanded && open ? nil : 3)
                        .fixedSize(horizontal: false, vertical: expanded && open)
                }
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

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.openURL) private var openURL
    @State private var expanded = false
    @State private var loadingChildren = false

    var body: some View {
        let workspace = app.workspaces[receipt.request.id.gateway]
        let taskFeed = workspace.map { app.taskFeed(for: $0) }
        let children = expanded ? (receipt.request.sessionID.flatMap { taskFeed?.children(forSession: $0) } ?? []) : []

        VStack(alignment: .leading, spacing: 8) {
            Button {
                withAnimation(reduceMotion ? nil : Theme.cardMotion) { expanded.toggle() }
            } label: {
                HStack(alignment: .top, spacing: 8) {
                    VStack(alignment: .leading, spacing: 8) {
                        HStack(spacing: 8) {
                            TaskFeedStatusIndicator(status: .readyForReview)
                            TagLabel(title: NeedsYouWidgetSource.kind(receipt.request), symbol: "checkmark", style: .neutral)
                        }
                        Text(VisibleText.of(receipt.request.title ?? String(localized: "Private request")))
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(Theme.secondaryText)
                            .multilineTextAlignment(.leading)
                        Label(receipt.line, systemImage: "checkmark.circle")
                            .font(.footnote.weight(.medium))
                            .foregroundStyle(Theme.secondaryText)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    NeedsYouChevron(expanded: expanded)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityValue(expanded ? String(localized: "Expanded") : String(localized: "Collapsed"))
            .accessibilityHint(expanded ? String(localized: "Hides request details") : String(localized: "Shows request details"))
            .accessibilityIdentifier("needsYou.widgetReceiptExpand")
            if expanded {
                VStack(alignment: .leading, spacing: 8) {
                    if let question = receipt.request.question {
                        Text(VisibleText.of(question))
                            .font(.footnote)
                            .foregroundStyle(Theme.secondaryText)
                            .multilineTextAlignment(.leading)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if let answer = receipt.answer {
                        Text("You answered: \(VisibleText.of(answer))")
                            .font(.footnote)
                            .fixedSize(horizontal: false, vertical: true)
                            .accessibilityIdentifier("needsYou.widgetSentAnswer")
                    }
                    if !children.isEmpty, let taskFeed {
                        let profile = receipt.request.profile ?? "default"
                        TaskFeedChildTree(
                            children: Array(children.prefix(4)),
                            overflowCount: max(0, children.count - 4),
                            trunkX: 11,
                            branchWidth: 32,
                            openChild: { child in
                                taskFeed.openChild(child, sessionID: receipt.request.sessionID,
                                                   profile: profile, title: receipt.request.title,
                                                   app: app, windowID: windowID) { openURL($0) }
                            },
                            openMore: {
                                if let session = receipt.request.sessionID {
                                    if let workspace { app.select(workspace.id, in: windowID) }
                                    taskFeed.openChat(session, profile: profile, title: receipt.request.title)
                                }
                            }
                        )
                    } else if receipt.request.question == nil, receipt.answer == nil, !loadingChildren {
                        Text("No additional details")
                            .font(.footnote)
                            .foregroundStyle(Theme.secondaryText)
                    }
                }
                .accessibilityIdentifier("needsYou.widgetReceiptDetails")
            }
            NeedsYouWidgetSource(app: app, request: receipt.request, date: receipt.date, windowID: windowID)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .boardCardSurface()
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("needsYou.widgetReceipt")
        .task(id: expanded) {
            guard expanded, let session = receipt.request.sessionID, let taskFeed else { return }
            loadingChildren = true
            defer { loadingChildren = false }
            await taskFeed.loadSessionArtifacts(sessionID: session,
                                                profile: receipt.request.profile ?? "default",
                                                title: receipt.request.title)
        }
    }
}

/// Who asked, in which chat and on which gateway, and when; a tap opens the chat.
private struct NeedsYouWidgetSource: View {
    let app: AppModel
    let request: WidgetRequest
    let date: Date?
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
                if let date {
                    Text(date, format: .dateTime.month(.abbreviated).day().hour().minute())
                        .foregroundStyle(Theme.secondaryText)
                }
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
        switch request.type {
        case "approval": "checkmark.shield"
        case "form": "list.clipboard"
        default: "questionmark.bubble"
        }
    }

    /// Who asks and for what, the line under the title (as Home says it).
    static func asks(_ request: WidgetRequest, app: AppModel) -> String {
        let roster = app.workspaces[request.id.gateway]?.roster
        let bot = VisibleText.of(roster?.bot(named: request.profile ?? "default")?.title ?? request.botName ?? request.profile ?? "Hermes")
        return switch request.type {
        case "approval": String(localized: "\(bot) needs your approval")
        case "form": String(localized: "\(bot) needs a few details")
        default: String(localized: "\(bot) asks")
        }
    }
}
