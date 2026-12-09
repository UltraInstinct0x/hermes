import HermesKit
import HermesPush
import SwiftUI

/// One wake in the feed (`docs/neo-tasks.md` §1): "Bot · Routine" and the time, the title, the
/// outcome line, and in orange what the Bot asked that still waits. The asked line is its own
/// button, to Needs You.
struct TaskFeedRow: View {
    let entry: TaskFeedEntry
    let roster: BotRoster?
    let open: () -> Void
    let openNeedsYou: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Button(action: open) {
                VStack(alignment: .leading, spacing: 4) {
                    HStack(alignment: .firstTextBaseline) {
                        Text(header)
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(Theme.secondaryText)
                            .lineLimit(1)
                        Spacer(minLength: 8)
                        if let started = entry.startedAt {
                            Text(started.formatted(date: .omitted, time: .shortened))
                                .font(.caption)
                                .foregroundStyle(Theme.secondaryText)
                        }
                    }
                    Text(VisibleText.of(entry.title))
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(Theme.primaryText)
                        .lineLimit(2)
                        .multilineTextAlignment(.leading)
                    TaskFeedOutcomeLine(outcome: entry.outcome, lineLimit: 2)
                }
                .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                .contentShape(Rectangle())
            }
            .buttonStyle(PressableStyle())
            .accessibilityElement(children: .combine)
            .accessibilityHint(Text("Shows what the run did"))
            .accessibilityIdentifier("tasks.row")
            if let asked = entry.asked {
                Button(action: openNeedsYou) {
                    Text("Asked you: \(VisibleText.of(asked)) · Needs You")
                        .font(.subheadline)
                        .foregroundStyle(Theme.warning)
                        .lineLimit(2)
                        .multilineTextAlignment(.leading)
                        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityHint(Text("Opens Needs You"))
                .accessibilityIdentifier("tasks.asked")
            }
        }
        .padding(12)
        .surface(radius: Theme.Radius.card)
    }

    private var header: String {
        "\(TaskFeedFormat.bot(entry.bot, roster: roster)) · \(TaskFeedFormat.wake(entry.wake))"
    }
}

/// A row's outcome (`docs/neo-tasks.md` §3): live work shimmers, the rest is still.
struct TaskFeedOutcomeLine: View {
    let outcome: TaskFeedEntry.Outcome
    var lineLimit: Int? = 2

    @ViewBuilder var body: some View {
        switch outcome {
        case .working(let words, let detail):
            HStack(spacing: 6) {
                ShimmerText(text: words, font: .subheadline, tone: .row)
                if let detail { detailText(detail) }
            }
        case .activity(let line, let detail):
            HStack(spacing: 6) {
                ActivityLineView(line: line, font: .subheadline)
                if let detail { detailText(detail) }
            }
        case .failed(let message):
            Label {
                Text(VisibleText.of(message)).lineLimit(lineLimit)
            } icon: {
                Image(systemName: "exclamationmark.triangle")
            }
            .font(.subheadline)
            .foregroundStyle(Theme.danger)
        case .replied(let line):
            Text(VisibleText.of(line))
                .font(.subheadline)
                .foregroundStyle(Theme.secondaryText)
                .lineLimit(lineLimit)
                .multilineTextAlignment(.leading)
        case .sent(let line):
            Text(line.map { String(localized: "Sent you: \(VisibleText.of($0))") } ?? String(localized: "Sent you the result"))
                .font(.subheadline)
                .foregroundStyle(Theme.secondaryText)
                .lineLimit(lineLimit)
                .multilineTextAlignment(.leading)
        case .notSent:
            Label("Couldn't send", systemImage: "exclamationmark.triangle")
                .font(.subheadline)
                .foregroundStyle(Theme.danger)
        case .stayedQuiet:
            Text("Stayed quiet")
                .font(.subheadline)
                .foregroundStyle(Theme.secondaryText)
        case .cardDone(let summary):
            Text(summary.map { String(localized: "Card done · \(VisibleText.of($0))") } ?? String(localized: "Card done"))
                .font(.subheadline)
                .foregroundStyle(Theme.secondaryText)
                .lineLimit(lineLimit)
                .multilineTextAlignment(.leading)
        case .note(let words):
            Text(words)
                .font(.subheadline)
                .foregroundStyle(Theme.secondaryText)
        case .none:
            EmptyView()
        }
    }

    private func detailText(_ detail: String) -> some View {
        Text("· \(detail)")
            .font(.subheadline)
            .foregroundStyle(Theme.secondaryText)
            .lineLimit(1)
    }
}
