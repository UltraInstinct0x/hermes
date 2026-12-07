import HermesActivityKit
import SwiftUI

/// The app's own icon, shared by the request activity and expanded Box alerts.
struct NeoActivityMark: View {
    var size: CGFloat = 20

    var body: some View {
        Image(ActivityBrand.markImageName)
            .resizable()
            .interpolation(.high)
            .scaledToFit()
            .frame(width: size, height: size)
            .clipShape(RoundedRectangle(cornerRadius: size * 0.225, style: .continuous))
            .accessibilityHidden(true)
    }
}

struct RequestActivityHeader: View {
    let title: String
    let countdown: RequestActivityPresentation.Countdown
    var outcomeSymbol: String? = nil

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Group {
                if let outcomeSymbol {
                    Image(systemName: outcomeSymbol)
                } else {
                    NeoActivityMark()
                }
            }
            .accessibilityHidden(true)
            Text(title)
                .font(.headline)
                .lineLimit(1)
            Spacer(minLength: 8)
            RequestCountdownView(countdown: countdown)
                .font(.headline.monospacedDigit())
        }
    }
}

struct RequestCountdownView: View {
    let countdown: RequestActivityPresentation.Countdown

    var body: some View {
        switch countdown {
        case .timer(let range):
            Text(timerInterval: range, countsDown: true, showsHours: false)
                .multilineTextAlignment(.trailing)
        case .waiting:
            Text(RequestActivityPresentation.waitingWord)
        case .none:
            EmptyView()
        }
    }
}
