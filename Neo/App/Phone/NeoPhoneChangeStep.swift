#if os(iOS)
import HermesBox
import HermesKit
import HermesPush
import SwiftUI

/// A phone change on the step of the Bot's `neo_calendar` / `neo_phone` call that asked for it (docs/neo-phone.md §2):
/// waiting with Approve and Decline, then what the answer was and when, for good. The answer is this phone's own record
/// (`NeoPhone.outcomes`, by the change's id), so it is still there after the chat reloads.
struct NeoPhoneChangeStep: View {
    let mention: PhoneChangeMention.Mention

    @State private var answering = false

    private var state: PhoneChangeStepState {
        PhoneChangeStepState.of(mention, waiting: NeoPhone.shared.waiting, outcomes: NeoPhone.shared.outcomes)
    }

    var body: some View {
        let state = state
        Group {
            switch state {
            case .waiting(let change):
                waiting(change)
            case .answered(let entry):
                answered(entry)
            case .queued:
                line(symbol: "clock", text: String(localized: "Waiting for this iPhone to make it"), color: Theme.secondaryText)
            case .unknown:
                line(symbol: "iphone", text: String(localized: "Sent to your iPhone"), color: Theme.secondaryText)
            }
        }
        .task(id: mention.id) {
            // Nothing here says what became of it yet: read the box's changes once (no push on a simulator).
            if case .unknown = state { NeoPhone.shared.lookUp(mention.id) }
        }
    }

    private func waiting(_ change: PhoneChange) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(VisibleText.of(change.summary))
                .font(.footnote)
                .foregroundStyle(Theme.primaryText)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 14) {
                Button {
                    answer { await NeoPhone.shared.approve(change.id) }
                } label: {
                    Text(change.kind == .runShortcut ? String(localized: "Run") : String(localized: "Approve"))
                        .font(.footnote.weight(.semibold))
                        .foregroundStyle(Theme.inkForeground)
                        .padding(.horizontal, 14)
                        .frame(minHeight: 32)
                        .background(Theme.ink, in: Capsule())
                        .contentShape(Capsule())
                }
                .buttonStyle(PressableStyle())
                .accessibilityIdentifier("phoneStep.approve")
                Button(String(localized: "Decline"), role: .destructive) {
                    answer { await NeoPhone.shared.decline(change.id) }
                }
                .font(.footnote.weight(.semibold))
                .buttonStyle(.borderless)
                .accessibilityIdentifier("phoneStep.decline")
                Text("Waiting for you")
                    .font(.caption)
                    .foregroundStyle(Theme.secondaryText)
            }
            .disabled(answering)
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("phoneStep.waiting")
    }

    private func answered(_ entry: PhoneChangeOutcomes.Entry) -> some View {
        let time = entry.at.formatted(date: Calendar.current.isDateInToday(entry.at) ? .omitted : .abbreviated, time: .shortened)
        let color = entry.answer == .failed ? Theme.danger : Theme.secondaryText
        return VStack(alignment: .leading, spacing: 2) {
            line(symbol: entry.symbol, text: "\(entry.line) · \(time)", color: color)
            Text(VisibleText.of(entry.summary))
                .font(.footnote)
                .foregroundStyle(Theme.secondaryText)
                .lineLimit(2)
            if entry.answer == .failed, let note = entry.note, !note.isEmpty {
                Text(VisibleText.of(note))
                    .font(.footnote)
                    .foregroundStyle(Theme.danger)
                    .lineLimit(2)
            }
        }
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("phoneStep.answered")
    }

    private func line(symbol: String, text: String, color: Color) -> some View {
        Label(text, systemImage: symbol)
            .font(.footnote.weight(.medium))
            .foregroundStyle(color)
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
    /// Whether one of this Bot Chat's steps asked for change `id` (the last 80 items and the live turn).
    func mentionsPhoneChange(_ id: String) -> Bool {
        guard isBotChat else { return false }
        var turns: [AssistantTurn] = items.suffix(80).compactMap { if case .assistant(let turn) = $0 { turn } else { nil } }
        if let live { turns.append(live.turn) }
        return turns.contains { turn in
            turn.steps.contains { step in
                guard case .tool(let tool) = step else { return false }
                return PhoneChangeMention.mention(tool: tool.name, result: tool.result)?.id == id
            }
        }
    }
}

extension AppModel {
    /// The open Bot Chats, on every gateway, whose Bot asked for change `id`: where its answer leaves a receipt.
    func phoneChangeChats(_ id: String) -> [ConversationModel] {
        workspaces.values.flatMap { workspace in
            (workspace.roster?.botConversations.values).map(Array.init) ?? []
        }
        .filter { $0.mentionsPhoneChange(id) }
    }
}
#endif
