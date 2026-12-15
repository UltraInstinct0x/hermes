import HermesKit
import HermesPush
import SwiftUI

/// One wake in the feed (`docs/neo-tasks.md` §1): a leading status indicator, title and short age,
/// colored status + outcome line, subtle Bot/wake meta, and a curved tree of nested artifacts,
/// child sessions (helpers), outputs, skills and spawned Board cards when the task produced any.
struct TaskFeedRow: View {
    let entry: TaskFeedEntry
    let roster: BotRoster?
    let now: Date
    let open: () -> Void
    let openNeedsYou: () -> Void
    let openChild: (TaskFeedEntry.Child) -> Void

    private static let maxInlineChildren = 3
    private static let leadingColumnWidth: CGFloat = 22
    private static let columnSpacing: CGFloat = 12

    var body: some View {
        let visibleChildren = Array(entry.children.prefix(Self.maxInlineChildren))
        let overflowCount = max(0, entry.children.count - visibleChildren.count)
        let hasTree = !visibleChildren.isEmpty

        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .top, spacing: Self.columnSpacing) {
                TaskFeedStatusIndicator(status: entry.status)
                    .padding(.top, 2)
                    .frame(width: Self.leadingColumnWidth)

                VStack(alignment: .leading, spacing: 0) {
                    Button(action: open) {
                        VStack(alignment: .leading, spacing: 3) {
                            HStack(alignment: .firstTextBaseline, spacing: 8) {
                                Text(VisibleText.of(entry.title))
                                    .font(.body.weight(.semibold))
                                    .foregroundStyle(Theme.primaryText)
                                    .lineLimit(2)
                                    .multilineTextAlignment(.leading)
                                Spacer(minLength: 8)
                                if let started = entry.startedAt {
                                    Text(TaskFeedFormat.shortAge(started, now: now))
                                        .font(.caption)
                                        .foregroundStyle(Theme.secondaryText)
                                        .monospacedDigit()
                                }
                            }
                            TaskFeedOutcomeLine(outcome: entry.outcome, status: entry.status, lineLimit: 2)
                            Text(meta)
                                .font(.caption)
                                .foregroundStyle(Theme.tertiaryText)
                                .lineLimit(1)
                                .padding(.top, 1)
                        }
                        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                        .padding(.bottom, hasTree ? 8 : 4)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(PressableStyle())
                    .accessibilityElement(children: .combine)
                    .accessibilityLabel(accessibilitySummary)
                    .accessibilityHint(Text("Shows what the run did"))
                    .accessibilityIdentifier("tasks.row")

                    if let asked = entry.asked {
                        Button(action: openNeedsYou) {
                            HStack(spacing: 4) {
                                Text("Needs you")
                                    .font(.subheadline.weight(.medium))
                                    .foregroundStyle(Theme.warning)
                                Text("· \(VisibleText.of(asked))")
                                    .font(.subheadline)
                                    .foregroundStyle(Theme.secondaryText)
                                    .lineLimit(2)
                                    .multilineTextAlignment(.leading)
                            }
                            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityHint(Text("Opens Needs You"))
                        .accessibilityIdentifier("tasks.asked")
                    }
                }
            }
            .background(alignment: .leading) {
                if hasTree {
                    TaskFeedTrunkShape(trunkX: Self.leadingColumnWidth / 2, topInset: 26)
                        .stroke(Theme.separator, style: StrokeStyle(lineWidth: 1.25, lineCap: .round))
                        .frame(width: Self.leadingColumnWidth)
                        .allowsHitTesting(false)
                }
            }

            if hasTree {
                TaskFeedChildTree(
                    children: visibleChildren,
                    overflowCount: overflowCount,
                    trunkX: Self.leadingColumnWidth / 2,
                    branchWidth: Self.leadingColumnWidth + Self.columnSpacing,
                    openChild: openChild,
                    openMore: open
                )
            }
        }
        .padding(.vertical, 6)
    }

    private var meta: String {
        "\(TaskFeedFormat.bot(entry.bot, roster: roster)) · \(TaskFeedFormat.wake(entry.wake))"
    }

    private var accessibilitySummary: String {
        "\(TaskFeedFormat.statusAccessibility(entry.status)), \(VisibleText.of(entry.title)), \(meta)"
    }
}

/// Leading semantic status glyph for a Tasks row (`docs/neo-tasks.md` §1).
/// Static while agent work runs so only the row's shimmer line animates (`AGENTS.md`).
struct TaskFeedStatusIndicator: View {
    let status: TaskFeedStatus

    var body: some View {
        Group {
            switch status {
            case .readyForReview:
                Circle()
                    .trim(from: 0.08, to: 0.92)
                    .stroke(Theme.success, style: StrokeStyle(lineWidth: 2, lineCap: .round))
                    .rotationEffect(.degrees(-90))
                    .frame(width: 18, height: 18)
            case .idle:
                Circle()
                    .stroke(Theme.secondaryText, style: StrokeStyle(lineWidth: 1.9, lineCap: .round, dash: [1.6, 3.8]))
                    .frame(width: 18, height: 18)
            case .running:
                ZStack {
                    Circle()
                        .stroke(Theme.hairline, lineWidth: 2)
                    Circle()
                        .trim(from: 0, to: 0.68)
                        .stroke(Theme.info, style: StrokeStyle(lineWidth: 2, lineCap: .round))
                        .rotationEffect(.degrees(-90))
                }
                .frame(width: 18, height: 18)
            case .needsYou:
                ZStack {
                    Circle()
                        .stroke(Theme.warning, lineWidth: 2)
                    Image(systemName: "exclamationmark")
                        .font(.system(size: 9, weight: .bold))
                        .foregroundStyle(Theme.warning)
                }
                .frame(width: 18, height: 18)
            case .failed:
                Image(systemName: "exclamationmark.circle")
                    .font(.system(size: 18, weight: .medium))
                    .foregroundStyle(Theme.danger)
            case .blocked:
                Image(systemName: "pause.circle")
                    .font(.system(size: 18, weight: .medium))
                    .foregroundStyle(Theme.caution)
            }
        }
        .frame(width: 22, height: 22)
        .accessibilityHidden(true)
    }
}

/// Vertical trunk dropping below a task's leading status indicator into its nested tree.
/// Drawn in a background so it never participates in row height negotiation.
nonisolated struct TaskFeedTrunkShape: Shape {
    let trunkX: CGFloat
    let topInset: CGFloat

    func path(in rect: CGRect) -> Path {
        var path = Path()
        guard rect.maxY > topInset else { return path }
        path.move(to: CGPoint(x: trunkX, y: topInset))
        path.addLine(to: CGPoint(x: trunkX, y: rect.maxY))
        return path
    }
}

/// A curved vertical-to-horizontal L-connector for one nested child card in Tasks.
/// Marked `nonisolated` so SwiftUI's off-main layout pass can evaluate `path(in:)` safely.
nonisolated struct TaskFeedBranchShape: Shape {
    let trunkX: CGFloat
    let isLast: Bool
    var cornerRadius: CGFloat = 10

    func path(in rect: CGRect) -> Path {
        var path = Path()
        let midY = rect.midY
        let r = min(cornerRadius, max(0, rect.maxX - trunkX), max(0, midY))
        path.move(to: CGPoint(x: trunkX, y: 0))
        if isLast {
            path.addLine(to: CGPoint(x: trunkX, y: midY - r))
        } else {
            path.addLine(to: CGPoint(x: trunkX, y: rect.maxY))
            path.move(to: CGPoint(x: trunkX, y: midY - r))
        }
        path.addQuadCurve(to: CGPoint(x: trunkX + r, y: midY), control: CGPoint(x: trunkX, y: midY))
        path.addLine(to: CGPoint(x: rect.maxX, y: midY))
        return path
    }
}

/// Nested tree of artifacts, files, links, helper sessions, outputs, skills and spawned cards
/// hanging below a task's leading status indicator (`docs/neo-tasks.md` §1a).
struct TaskFeedChildTree: View {
    let children: [TaskFeedEntry.Child]
    let overflowCount: Int
    let trunkX: CGFloat
    let branchWidth: CGFloat
    /// Needs You opens each row on its own as it reaches the focus line (`docs/neo-requests.md`).
    var followsFocus = false
    let openChild: (TaskFeedEntry.Child) -> Void
    let openMore: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(children.enumerated()), id: \.element.id) { index, child in
                let isLast = overflowCount == 0 && index == children.count - 1
                branchRow(isLast: isLast) {
                    if followsFocus {
                        NeedsYouFocusDetail { open in
                            TaskFeedChildCard(child: child, expanded: open) { openChild(child) }
                        }
                    } else {
                        TaskFeedChildCard(child: child) { openChild(child) }
                    }
                }
            }
            if overflowCount > 0 {
                branchRow(isLast: true) {
                    Button(action: openMore) {
                        HStack(spacing: 6) {
                            Text("+\(overflowCount) more")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(Theme.secondaryText)
                            Image(systemName: "chevron.right")
                                .font(.caption2.weight(.semibold))
                                .foregroundStyle(Theme.tertiaryText)
                        }
                        .padding(.horizontal, 12)
                        .frame(minHeight: 36)
                        .background(Theme.surface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                        .overlay {
                            RoundedRectangle(cornerRadius: 10, style: .continuous)
                                .strokeBorder(Theme.hairline, lineWidth: 1)
                        }
                    }
                    .buttonStyle(PressableStyle())
                    .accessibilityIdentifier("tasks.treeMore")
                }
            }
        }
        .accessibilityIdentifier("tasks.tree")
    }

    private func branchRow<Content: View>(isLast: Bool, @ViewBuilder content: () -> Content) -> some View {
        content()
            .padding(.vertical, 4)
            .padding(.leading, branchWidth)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(alignment: .leading) {
                TaskFeedBranchShape(trunkX: trunkX, isLast: isLast)
                    .stroke(Theme.separator, style: StrokeStyle(lineWidth: 1.25, lineCap: .round, lineJoin: .round))
                    .frame(width: branchWidth)
                    .allowsHitTesting(false)
            }
    }
}

/// One nested artifact, helper session, output, skill or Board card in the Tasks tree.
struct TaskFeedChildCard: View {
    let child: TaskFeedEntry.Child
    /// Shows the whole title and where the item lives, as Needs You does for the row in focus.
    var expanded = false
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            VStack(alignment: .leading, spacing: 4) {
                Text(VisibleText.of(child.title))
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(Theme.primaryText)
                    .lineLimit(expanded ? nil : 2)
                    .multilineTextAlignment(.leading)
                HStack(spacing: 5) {
                    Image(systemName: symbol)
                        .font(.caption2.weight(.medium))
                        .foregroundStyle(accentColor)
                    if isLiveHelper {
                        ShimmerText(text: subtitle, font: .caption, tone: .row)
                    } else {
                        Text(subtitle)
                            .font(.caption)
                            .foregroundStyle(Theme.secondaryText)
                            .lineLimit(1)
                    }
                }
                if expanded, let location {
                    Text(VisibleText.of(location))
                        .font(.caption)
                        .foregroundStyle(Theme.tertiaryText)
                        .multilineTextAlignment(.leading)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 10)
            .frame(minWidth: 170, maxWidth: expanded ? .infinity : 320, minHeight: 44, alignment: .leading)
            .background(Theme.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            .overlay {
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .strokeBorder(Theme.hairline, lineWidth: 1)
            }
            .contentShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        }
        .buttonStyle(PressableStyle())
        .accessibilityElement(children: .combine)
        .accessibilityLabel(Text("\(VisibleText.of(child.title)), \(subtitle)"))
        .accessibilityHint(Text(hint))
        .accessibilityIdentifier("tasks.treeItem")
    }

    /// The file's path or the link's address, shown when the row is expanded.
    private var location: String? {
        switch child.kind {
        case .file(_, let path, _): path.isEmpty ? nil : path
        case .link(_, let url): url.isEmpty ? nil : url
        default: nil
        }
    }

    private var isLiveHelper: Bool {
        if case .helper(_, let live) = child.kind { return live }
        return false
    }

    private var accentColor: Color {
        switch child.kind {
        case .helper(_, true): Theme.info
        case .card(_, let column):
            switch column {
            case "running": Theme.info
            case "done", "review": Theme.success
            case "blocked": Theme.caution
            default: Theme.secondaryText
            }
        default: Theme.secondaryText
        }
    }

    private var symbol: String {
        switch child.kind {
        case .artifact(let format, _, _):
            format.lowercased() == "html" ? "globe" : "doc.richtext"
        case .file(_, _, let media):
            switch media {
            case .picture: "photo"
            case .video: "play.rectangle"
            case nil: "doc.text"
            }
        case .link: "link"
        case .output: "doc.plaintext"
        case .helper: "person.2"
        case .card: "rectangle.on.rectangle"
        case .skill: "book.closed"
        }
    }

    private var subtitle: String {
        switch child.kind {
        case .artifact(let format, _, let versions):
            let base = format.isEmpty ? String(localized: "Artifact") : String(localized: "Artifact · \(format.uppercased())")
            return versions > 1 ? String(localized: "\(base) · v\(versions)") : base
        case .file(let format, _, let media):
            switch media {
            case .picture:
                return format.isEmpty ? String(localized: "Picture") : String(localized: "Picture · \(format.uppercased())")
            case .video:
                return format.isEmpty ? String(localized: "Video") : String(localized: "Video · \(format.uppercased())")
            case nil:
                return format.isEmpty ? String(localized: "Document") : String(localized: "Document · \(format.uppercased())")
            }
        case .link(let host, _):
            return host.isEmpty ? String(localized: "Link") : String(localized: "Link · \(host)")
        case .output:
            return String(localized: "Document · Output")
        case .helper(_, let isLive):
            return isLive ? String(localized: "Helper · Running") : String(localized: "Helper")
        case .card(_, let column):
            return String(localized: "Board card · \(TaskFeedFormat.cardColumn(column))")
        case .skill:
            return String(localized: "Skill")
        }
    }

    private var hint: String {
        switch child.kind {
        case .artifact: String(localized: "Opens the run's chat")
        case .file: String(localized: "Opens the file in the Inspector")
        case .link: String(localized: "Opens the link")
        case .output, .skill: String(localized: "Opens the run's detail")
        case .helper: String(localized: "Opens the helper's chat")
        case .card: String(localized: "Opens the Board card")
        }
    }
}

/// A row's outcome (`docs/neo-tasks.md` §3): live work shimmers; finished rows lead with a
/// semantic status label colored by state, followed by the summary text.
struct TaskFeedOutcomeLine: View {
    let outcome: TaskFeedEntry.Outcome
    var status: TaskFeedStatus?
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
            statusLine(label: String(localized: "Failed"), color: Theme.danger, detail: VisibleText.of(message))
        case .replied(let line):
            statusLine(label: String(localized: "Ready"), color: Theme.success, detail: VisibleText.of(line))
        case .sent(let line):
            statusLine(label: String(localized: "Sent"), color: Theme.success,
                       detail: line.map { VisibleText.of($0) } ?? String(localized: "Sent you the result"))
        case .notSent:
            statusLine(label: String(localized: "Couldn't send"), color: Theme.danger, detail: nil)
        case .stayedQuiet:
            statusLine(label: String(localized: "Idle"), color: Theme.secondaryText, detail: String(localized: "Stayed quiet"))
        case .cardDone(let summary):
            statusLine(label: String(localized: "Done"), color: Theme.success, detail: summary.map { VisibleText.of($0) })
        case .note(let words):
            let color: Color = switch status {
            case .blocked: Theme.caution
            case .readyForReview: Theme.success
            default: Theme.secondaryText
            }
            statusLine(label: words, color: color, detail: nil)
        case .none:
            EmptyView()
        }
    }

    private func statusLine(label: String, color: Color, detail: String?) -> some View {
        Group {
            if let detail, !detail.isEmpty {
                Text("\(Text(label).foregroundStyle(color).fontWeight(.medium)) · \(Text(detail).foregroundStyle(Theme.secondaryText))")
            } else {
                Text(label)
                    .fontWeight(.medium)
                    .foregroundStyle(color)
            }
        }
        .font(.subheadline)
        .lineLimit(lineLimit)
        .multilineTextAlignment(.leading)
    }

    private func detailText(_ detail: String) -> some View {
        Text("· \(detail)")
            .font(.subheadline)
            .foregroundStyle(Theme.secondaryText)
            .lineLimit(1)
    }
}
