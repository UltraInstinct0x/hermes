import ActivityKit
import AppIntents
import HermesActivityKit
import HermesPush
import SwiftUI
import WidgetKit

/// Approvals and questions on the lock screen, with the seconds that remain, the command or question
/// clipped, and buttons that answer without opening the app. A tap opens the Waiting list.
struct NeoRequestLiveActivity: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: RequestActivityAttributes.self) { context in
            RequestLockScreenView(presentation: RequestActivityPresentation(context.state), isStale: context.isStale)
                .padding(16)
                .widgetURL(requestLink(context.state).url)
        } dynamicIsland: { context in
            let presentation = RequestActivityPresentation(context.state)
            return DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    RequestLeadingIcon(presentation: presentation, markSize: 28)
                        .font(.title2)
                        .accessibilityHidden(true)
                }
                DynamicIslandExpandedRegion(.trailing, priority: 1) {
                    RequestCountdownView(countdown: presentation.countdown)
                        .font(.title3.monospacedDigit())
                        .fixedSize(horizontal: true, vertical: false)
                }
                DynamicIslandExpandedRegion(.center) {
                    Text(presentation.title)
                        .font(.headline)
                        .lineLimit(1)
                }
                DynamicIslandExpandedRegion(.bottom) {
                    RequestButtons(presentation: presentation, isStale: context.isStale, maxHeight: 108)
                }
            } compactLeading: {
                RequestLeadingIcon(presentation: presentation)
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel(presentation.accessibilityLabel(now: Date()))
            } compactTrailing: {
                RequestCountdownView(countdown: presentation.countdown)
                    .font(.caption.monospacedDigit())
                    .frame(maxWidth: 52)
            } minimal: {
                RequestLeadingIcon(presentation: presentation)
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel(presentation.accessibilityLabel(now: Date()))
            }
            .widgetURL(requestLink(context.state).url)
        }
    }
}

private func requestLink(_ state: RequestActivityAttributes.ContentState) -> ActivityLink {
    if let reference = RequestReference(state) { return .request(reference) }
    if !state.botKey.isEmpty, !state.requestId.isEmpty { return .lookup(botKey: state.botKey, requestId: state.requestId) }
    return state.botKey.isEmpty ? .waiting : .bot(key: state.botKey)
}

/// The leading icon: the app's mark while the request waits (the title says whether it is an approval, a question or
/// a prompt for the computer), the result's symbol once it is finished.
struct RequestLeadingIcon: View {
    let presentation: RequestActivityPresentation
    var markSize: CGFloat = 20

    var body: some View {
        if let symbol = presentation.outcomeSymbol {
            Image(systemName: symbol)
        } else {
            NeoActivityMark(size: markSize)
        }
    }
}

struct RequestLockScreenView: View {
    let presentation: RequestActivityPresentation
    let isStale: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            RequestActivityHeader(title: presentation.title, countdown: isStale ? .none : presentation.countdown,
                                  outcomeSymbol: presentation.outcomeSymbol)
            if isStale && presentation.state.outcome == nil {
                Text("Not updating. Open Hermes Neo to answer.")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
            RequestButtons(presentation: presentation, isStale: isStale, maxHeight: 156)
        }
        .accessibilityElement(children: .contain)
    }
}

/// Approve once and Deny, a question's choices (up to three), or "Open to answer" as a link. Buttons are
/// hidden while stale: a stale request may be gone, so the app is the place to answer.
struct RequestButtons: View {
    let presentation: RequestActivityPresentation
    let isStale: Bool
    let maxHeight: CGFloat

    var body: some View {
        let actions = presentation.actions(lockScreenAnswersEnabled: NotificationCatalog.neoLockScreenAnswersEnabled, isStale: isStale)
        ViewThatFits(in: .vertical) {
            RequestActionContent(presentation: presentation, actions: actions, full: true, maxHeight: maxHeight)
                .fixedSize(horizontal: false, vertical: true)
            RequestActionContent(presentation: presentation, actions: fallback(for: actions), full: false, maxHeight: maxHeight)
        }
        .frame(maxHeight: maxHeight)
    }

    private func fallback(for actions: [RequestActivityPresentation.Action]) -> [RequestActivityPresentation.Action] {
        if actions.isEmpty { return [] }
        return actions.contains(.typeAnAnswer) ? [.typeAnAnswer] : [.openToAnswer]
    }
}

private struct RequestActionContent: View {
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    let presentation: RequestActivityPresentation
    let actions: [RequestActivityPresentation.Action]
    let full: Bool
    let maxHeight: CGFloat

    private var shown: String {
        actions.contains(.approve) ? presentation.state.command ?? "" : presentation.body
    }

    var body: some View {
        if actions.contains(.typeAnAnswer), actions.contains(where: \.isInlineAnswer) {
            if dynamicTypeSize < .accessibility3 {
                VStack(alignment: .leading, spacing: 0) {
                    RequestPromptRow(maxHeight: maxHeight) {
                        prompt(lineLimit: nil, font: .footnote)
                        Link(destination: requestLink(presentation.state).url) {
                            Text(presentation.title(for: .typeAnAnswer))
                                .font(.caption)
                                .fixedSize()
                                .frame(minHeight: 32)
                                .contentShape(Rectangle())
                        }
                        .accessibilityLabel(presentation.accessibilityLabel(for: .typeAnAnswer))
                        prompt(lineLimit: 2, font: .footnote).hidden().accessibilityHidden(true)
                    }
                    answerRow(choiceHeightLimit: maxHeight)
                }
            } else {
                linkOnly(.typeAnAnswer)
            }
        } else {
            VStack(alignment: .leading, spacing: 4) {
                prompt(lineLimit: full && actions.contains(.approve) ? nil : 2)
                if actions.contains(where: \.isInlineAnswer) {
                    ViewThatFits(in: .horizontal) {
                        answerRow()
                        button(for: .openToAnswer)
                    }
                } else if let action = actions.first {
                    button(for: action)
                }
            }
        }
    }

    @ViewBuilder
    private func prompt(lineLimit: Int?, font: Font = .subheadline) -> some View {
        if !shown.isEmpty {
            Text(VisibleText.of(shown))
                .font(font)
                .lineLimit(lineLimit)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func answerRow(choiceHeightLimit: CGFloat? = nil) -> some View {
        RequestAnswerRow(choiceHeightLimit: choiceHeightLimit) {
            inlineButton(at: 0)
            inlineButton(at: 1)
            inlineButton(at: 2)
        }
    }

    private func linkOnly(_ action: RequestActivityPresentation.Action) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            prompt(lineLimit: 2)
            button(for: action)
        }
    }

    @ViewBuilder
    private func inlineButton(at index: Int) -> some View {
        if actions.indices.contains(index), actions[index].isInlineAnswer { button(for: actions[index]) }
    }

    @ViewBuilder
    private func button(for action: RequestActivityPresentation.Action) -> some View {
        switch action {
        case .approve, .deny, .choice:
            if let reference = RequestReference(presentation.state), let text = presentation.textToVerify(for: action) {
                let intent = NeoAnswerRequestIntent(reference: reference, shown: text, action: action)
                switch action {
                case .approve:
                    Button(intent: intent) { label(for: action, symbol: "checkmark") }
                        .buttonStyle(.borderedProminent)
                        .accessibilityLabel(presentation.accessibilityLabel(for: action))
                case .deny:
                    Button(role: .destructive, intent: intent) { label(for: action, symbol: "xmark") }
                        .buttonStyle(.bordered)
                        .accessibilityLabel(presentation.accessibilityLabel(for: action))
                case .choice:
                    Button(intent: intent) {
                        Text(presentation.title(for: action))
                            .fixedSize()
                            .frame(maxWidth: .infinity, minHeight: 30)
                    }
                        .buttonStyle(.bordered)
                        .frame(minHeight: 44)
                        .accessibilityLabel(presentation.accessibilityLabel(for: action))
                case .openToAnswer, .typeAnAnswer:
                    EmptyView()
                }
            }
        case .openToAnswer, .typeAnAnswer:
            Link(destination: requestLink(presentation.state).url) {
                label(for: action, symbol: "arrow.up.forward.app")
            }
            .buttonStyle(.bordered)
            .accessibilityLabel(presentation.accessibilityLabel(for: action))
        }
    }

    @ViewBuilder
    private func label(for action: RequestActivityPresentation.Action, symbol: String) -> some View {
        Label(presentation.title(for: action), systemImage: symbol)
            .lineLimit(1)
            .minimumScaleFactor(0.8)
            .frame(maxWidth: .infinity, minHeight: 44)
    }
}

private nonisolated struct RequestPromptRow: Layout {
    let maxHeight: CGFloat
    private let spacing: CGFloat = 8

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        guard subviews.count == 3 else { return .zero }
        let link = subviews[1].sizeThatFits(.unspecified)
        let minimumWidth = subviews[0].sizeThatFits(.zero).width + spacing + link.width
        let idealWidth = subviews[0].sizeThatFits(.unspecified).width + spacing + link.width
        let width = max(proposal.width ?? idealWidth, minimumWidth)
        let prompt = ProposedViewSize(width: width - link.width - spacing, height: nil)
        let fullHeight = subviews[0].sizeThatFits(prompt).height
        let twoLineHeight = subviews[2].sizeThatFits(prompt).height
        let height = fullHeight <= twoLineHeight ? max(fullHeight, link.height) : maxHeight + 1
        return CGSize(width: width, height: height)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        guard subviews.count == 3 else { return }
        let link = subviews[1].sizeThatFits(.unspecified)
        let prompt = ProposedViewSize(width: max(0, bounds.width - link.width - spacing), height: nil)
        subviews[0].place(at: CGPoint(x: bounds.minX, y: bounds.midY), anchor: .leading, proposal: prompt)
        subviews[1].place(at: CGPoint(x: bounds.maxX, y: bounds.midY), anchor: .trailing, proposal: .unspecified)
    }
}

private nonisolated struct RequestAnswerRow: Layout {
    let choiceHeightLimit: CGFloat?
    private let spacing: CGFloat = 8

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        guard !subviews.isEmpty else { return .zero }
        let idealButtonWidth = subviews.map { $0.sizeThatFits(.unspecified).width }.max() ?? 0
        let gaps = spacing * CGFloat(subviews.count - 1)
        let width = proposal.width ?? (idealButtonWidth * CGFloat(subviews.count) + gaps)
        let buttonWidth = slotWidth(in: width, count: subviews.count)
        if let choiceHeightLimit, buttonWidth < idealButtonWidth {
            return CGSize(width: width, height: choiceHeightLimit + 1)
        }
        let slot = ProposedViewSize(width: buttonWidth, height: nil)
        return CGSize(width: width, height: subviews.map { $0.sizeThatFits(slot).height }.max() ?? 0)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        guard !subviews.isEmpty else { return }
        let width = slotWidth(in: bounds.width, count: subviews.count)
        let slot = ProposedViewSize(width: width, height: bounds.height)
        for (index, subview) in subviews.enumerated() {
            subview.place(at: CGPoint(x: bounds.minX + (width + spacing) * CGFloat(index), y: bounds.midY),
                          anchor: .leading, proposal: slot)
        }
    }

    private func slotWidth(in total: CGFloat, count: Int) -> CGFloat {
        max(0, total - spacing * CGFloat(count - 1)) / CGFloat(count)
    }
}

private extension RequestActivityPresentation.Action {
    var isInlineAnswer: Bool {
        switch self {
        case .approve, .deny, .choice: true
        case .openToAnswer, .typeAnAnswer: false
        }
    }
}
