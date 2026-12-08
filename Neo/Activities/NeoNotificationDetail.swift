import HermesActivityKit
import HermesBox
import HermesPush
import SwiftUI
import UserNotifications

struct NeoNotificationDetail: View {
    let content: UNNotificationContent
    private let state: RequestActivityAttributes.ContentState?
    private let presentation: RequestActivityPresentation?

    init?(content: UNNotificationContent) {
        guard BoxRequestNotifications.isBoxNotification(content.userInfo) else { return nil }
        self.content = content
        state = BoxRequestNotifications.contentState(content.userInfo)
        presentation = state.map(RequestActivityPresentation.init)
    }

    private var availableActions: [RequestActivityPresentation.Action] {
        presentation?.actions(lockScreenAnswersEnabled: NotificationCatalog.neoLockScreenAnswersEnabled,
                              isStale: false) ?? []
    }

    var body: some View {
        let fullCommand = availableActions.contains(.approve) ? state?.command : nil
        VStack(alignment: .leading, spacing: 10) {
            RequestActivityHeader(title: content.title, countdown: presentation?.countdown ?? .waiting)
            Text(VisibleText.of(fullCommand ?? state.flatMap { $0.detail.isEmpty ? nil : $0.detail } ?? content.body))
                .font(fullCommand == nil ? .subheadline : .system(.subheadline, design: .monospaced))
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    var actions: [UNNotificationAction] {
        availableActions.compactMap { action in
            guard let presentation, let state else { return nil }
            if action == .openToAnswer {
                guard RequestReference(state) != nil else { return nil }
                return UNNotificationAction(identifier: BoxRequestNotifications.typeAction,
                                            title: presentation.title(for: action), options: [.foreground])
            }
            let options: UNNotificationActionOptions = action == .typeAnAnswer ? [.foreground]
                : action == .deny ? [.authenticationRequired, .destructive] : [.authenticationRequired]
            return UNNotificationAction(identifier: BoxRequestNotifications.identifier(for: action),
                                        title: VisibleText.of(presentation.title(for: action)), options: options)
        }
    }
}
