#if os(iOS)
import Foundation
import HermesBox
import HermesPush
import UIKit
import UserNotifications

/// Hermes Neo: the notifications of "Phone for your Bots" (docs/neo-phone.md §4). The box's push carries the approval
/// (`neo.phone.change`, or `neo.phone.run` for a shortcut, which has to open Neo) with kind-level text, and its words
/// sealed to this phone, which the notification service opens (`NeoNotificationService`, `PhoneNotice`); Neo posts
/// the same one itself for a change a sync found without its push, and a line when it made a change without asking.
enum NeoPhoneNotifications {
    static let changeCategory = PhoneNotice.changeCategory
    static let runCategory = PhoneNotice.runCategory
    static let approveAction = "neo.phone.approve"
    static let runAction = "neo.phone.run"
    static let declineAction = "neo.phone.decline"
    static let threadID = PhoneNotice.threadID

    static var categories: Set<UNNotificationCategory> {
        let decline = UNNotificationAction(identifier: declineAction, title: "Decline", options: [.destructive])
        // Approve changes this phone's data, so it needs the phone unlocked; Run opens Neo, which the Shortcuts app needs.
        let approve = UNNotificationAction(identifier: approveAction, title: "Approve", options: [.authenticationRequired])
        let run = UNNotificationAction(identifier: runAction, title: "Run", options: [.foreground])
        return [
            UNNotificationCategory(identifier: changeCategory, actions: [approve, decline], intentIdentifiers: [], options: []),
            UNNotificationCategory(identifier: runCategory, actions: [run, decline], intentIdentifiers: [], options: []),
        ]
    }

    static func identifier(_ changeID: String) -> String { "neo-phone-\(changeID)" }

    /// The change id a notification or push is about, from its `neoPhone` part.
    nonisolated static func changeID(_ userInfo: [AnyHashable: Any]) -> String? {
        PhoneNotice.changeID(userInfo)
    }

    /// One of ours: Approve, Run or Decline answers the change the person saw, by its id; a tap opens it in Neo.
    nonisolated static func handle(_ response: UNNotificationResponse, completion: @escaping @Sendable () -> Void) -> Bool {
        guard let id = changeID(response.notification.request.content.userInfo) else { return false }
        let action = response.actionIdentifier
        Task { @MainActor in
            switch action {
            case approveAction, runAction: await NeoPhone.shared.approve(id)
            case declineAction: await NeoPhone.shared.decline(id)
            case UNNotificationDefaultActionIdentifier: await NeoPhone.shared.present(id)
            default: break
            }
            completion()
        }
        return true
    }

    /// The approval, posted by Neo.
    @MainActor
    static func ask(_ change: PhoneChange) async {
        let content = UNMutableNotificationContent()
        content.title = PhoneNotice.hiddenTitle(change.kind)
        content.body = hidesDetails ? PhoneNotice.hiddenBody : VisibleText.of(change.summary)
        content.sound = .default
        content.categoryIdentifier = change.kind == .runShortcut ? runCategory : changeCategory
        content.threadIdentifier = threadID
        content.userInfo = ["neoPhone": ["changeId": change.id, "kind": change.kind.rawValue]]
        try? await UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: identifier(change.id), content: content, trigger: nil))
    }

    /// A change made without asking: the person still hears about it.
    @MainActor
    static func announce(_ change: PhoneChange) async {
        await post(title: "Done for your Bot", body: hidesDetails ? PhoneNotice.hiddenBody : change.summary, id: change.id)
    }

    @MainActor
    static func announceFailure(_ change: PhoneChange, note: String) async {
        await post(title: "Couldn't do this for your Bot", body: hidesDetails ? PhoneNotice.hiddenBody : "\(change.summary)\n\(note)", id: change.id)
    }

    /// Phone change alerts set to Hide details: Neo's own phone notifications read like the box's kind-level push.
    @MainActor
    private static var hidesDetails: Bool { NeoPhone.shared.alertDetail == .hide }

    @MainActor
    private static func post(title: String, body: String, id: String) async {
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        content.threadIdentifier = threadID
        try? await UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: "neo-phone-done-\(id)", content: content, trigger: nil))
    }
}
#endif
