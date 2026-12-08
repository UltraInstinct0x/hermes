import AppIntents
import HermesPush
import SwiftUI

/// `liveActivityTalk`: the face, name and elapsed time, then the status, last words, Mute and End.
struct NeoTalkLockScreen: View {
    let attributes: TalkActivityAttributes
    let state: TalkActivityAttributes.ContentState

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                TalkFace(attributes: attributes, state: state, size: 28)
                Text(attributes.title)
                    .font(.headline)
                    .lineLimit(1)
                Spacer(minLength: 8)
                Text(attributes.startedAt, style: .timer)
                    .font(.headline.monospacedDigit())
                    .multilineTextAlignment(.trailing)
            }
            Text(TalkStatusLine(attributes: attributes, state: state).phase)
                .font(.subheadline)
                .foregroundStyle(.secondary)
            if let line = state.line {
                Text("“\(line)”")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
            HStack(spacing: 12) {
                Button(intent: TalkMuteIntent()) {
                    Image(systemName: state.isMuted ? "mic.slash.fill" : "mic.fill")
                        .frame(width: 44, height: 44)
                }
                .buttonStyle(.borderedProminent)
                .buttonBorderShape(.circle)
                .tint(state.isMuted ? Color.primary : Color.secondary.opacity(0.35))
                .foregroundStyle(state.isMuted ? Color(uiColor: .systemBackground) : Color.primary)
                .accessibilityLabel(state.isMuted ? "Unmute" : "Mute")
                Button(intent: TalkEndIntent()) {
                    Label("End", systemImage: "phone.down.fill")
                        .frame(maxWidth: .infinity, minHeight: 44)
                }
                .buttonStyle(.borderedProminent)
                .buttonBorderShape(.capsule)
                .tint(Palette.danger)
                .accessibilityLabel("End call")
            }
        }
        .accessibilityElement(children: .contain)
    }
}
