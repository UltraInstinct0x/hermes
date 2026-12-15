#if os(iOS)
import HermesBox
import HermesKit
import HermesPush
import SwiftUI

/// A phone change waiting for the person, as a card (docs/neo-phone.md §5): in Needs You, and in the chat of the Bot
/// that asked. Every place answers the same change by its id through `NeoPhone.approve`/`decline`, so `PhoneGate` still
/// decides, and an answer anywhere (here, the other card, the notification) takes the change off every place.
struct NeoPhoneChangeCard: View {
    let change: PhoneChange
    /// The Bot that asked, when the card is in its chat or the chat is known.
    var asker: String?
    /// In Needs You it wears the hub's card header (prototype); in a chat it stays the chat's card.
    var inNeedsYou = false

    @State private var answering = false

    var body: some View {
        if inNeedsYou {
            content.boardCardSurface()
                .accessibilityElement(children: .contain)
        } else {
            content
                .padding(12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Theme.surface, in: RoundedRectangle(cornerRadius: Theme.Radius.card))
                .overlay { RoundedRectangle(cornerRadius: Theme.Radius.card).strokeBorder(Theme.hairline, lineWidth: 1) }
                .accessibilityElement(children: .contain)
                .accessibilityIdentifier("phoneChange.card")
        }
    }

    private var content: some View {
        VStack(alignment: .leading, spacing: 10) {
            if inNeedsYou {
                let who = VisibleText.of(asker ?? "Hermes")
                NeedsYouTaskHeader(title: change.summary, symbol: symbol,
                                   kind: change.kind == .runShortcut ? String(localized: "\(who) wants to run a shortcut")
                                                                      : String(localized: "\(who) wants to change this iPhone"),
                                   since: change.createdAt) { EmptyView() }
                    .accessibilityIdentifier("phoneChange.title")
            } else {
                Label(title, systemImage: symbol)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(Theme.primaryText)
                    .accessibilityIdentifier("phoneChange.title")
                Text(VisibleText.of(change.summary))
                    .font(.subheadline)
                    .foregroundStyle(Theme.primaryText)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let reason = change.reason, !reason.isEmpty {
                Text(VisibleText.of(reason))
                    .font(.footnote)
                    .foregroundStyle(Theme.secondaryText)
                    .fixedSize(horizontal: false, vertical: true)
            }
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) { approveButton; declineButton }
                VStack(alignment: .leading, spacing: 8) { approveButton; declineButton }
            }
            .disabled(answering)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var title: String {
        let what = change.kind == .runShortcut ? String(localized: "Run a shortcut on this iPhone?") : String(localized: "Change this iPhone?")
        guard let asker, !asker.isEmpty else { return what }
        return change.kind == .runShortcut ? String(localized: "\(asker) wants to run a shortcut") : String(localized: "\(asker) wants to change this iPhone")
    }

    private var symbol: String {
        switch change.kind.area {
        case .calendar: "calendar"
        case .reminders: "checklist"
        case .alarms: "alarm"
        case .shortcuts: "square.stack.3d.up"
        }
    }

    private var approveButton: some View {
        Button {
            answer { await NeoPhone.shared.approve(change.id) }
        } label: {
            Text(change.kind == .runShortcut ? String(localized: "Run") : String(localized: "Approve"))
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(Theme.inkForeground)
                .padding(.horizontal, 18)
                .frame(minHeight: 44)
                .background(Theme.ink, in: Capsule())
                .contentShape(Capsule())
        }
        .buttonStyle(PressableStyle())
        .accessibilityIdentifier("phoneChange.approve")
    }

    private var declineButton: some View {
        Button(String(localized: "Decline"), role: .destructive) {
            answer { await NeoPhone.shared.decline(change.id) }
        }
        .font(.subheadline.weight(.semibold))
        .frame(minHeight: 44)
        .buttonStyle(.borderless)
        .accessibilityIdentifier("phoneChange.decline")
    }

    private func answer(_ work: @escaping @MainActor () async -> Void) {
        answering = true
        Task {
            await work()
            answering = false
        }
    }
}

extension ConversationModel {
    /// The phone change this chat's Bot asked for that still waits for the person: the newest step of `neo_calendar`
    /// or `neo_phone` whose result names a change `NeoPhone` has waiting (`PhoneChangeMention`). The plugin doesn't
    /// record which Bot asked, so the chat's own step is what ties the change to it.
    var waitingPhoneChange: PhoneChange? {
        guard isBotChat else { return nil }
        let waiting = NeoPhone.shared.waiting
        var turns: [AssistantTurn] = items.suffix(40).compactMap { if case .assistant(let turn) = $0 { turn } else { nil } }
        if let live { turns.append(live.turn) }
        for turn in turns.reversed() {
            for step in turn.steps.reversed() {
                guard case .tool(let tool) = step,
                      let id = PhoneChangeMention.waitingChangeID(tool: tool.name, result: tool.result) else { continue }
                if let change = waiting.first(where: { $0.id == id }) { return change }
                // Not known here yet (or answered already): read the box's changes for it once.
                NeoPhone.shared.lookUp(id)
            }
        }
        return nil
    }
}
#endif
