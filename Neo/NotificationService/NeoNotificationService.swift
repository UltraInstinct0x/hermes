import HermesBox
import HermesPush
import UserNotifications

/// Hermes Neo: the notification service's entry point (`Neo/NotificationService-Info.plist`). A Bot's change for this
/// phone (`neoPhone`, docs/neo-phone.md §4) arrives with kind-level text only; its words come sealed to this phone's
/// own key, and are opened here (`PhoneNotice`). Every other notice goes to upstream's `NotificationService`
/// unchanged, so upstream's file stays as it is.
///
/// If the change can't be opened (no key yet, another phone's key, an older box), or the person chose Hide details,
/// the notification keeps the kind-level text; Approve and Decline still answer the change by its id.
nonisolated final class NeoNotificationService: UNNotificationServiceExtension, @unchecked Sendable {
    private let upstream = NotificationService()

    override func didReceive(_ request: UNNotificationRequest, withContentHandler contentHandler: @escaping (UNNotificationContent) -> Void) {
        guard request.content.userInfo["neoPhone"] != nil else {
            upstream.didReceive(request, withContentHandler: contentHandler)
            return
        }
        contentHandler(Self.fill(request.content))
    }

    override func serviceExtensionTimeWillExpire() {
        upstream.serviceExtensionTimeWillExpire()
    }

    /// The change's own words, its category (Approve or Run, and Decline) and thread; the original when it can't open
    /// or the person chose Hide details (Settings → Phone for your Bots → Phone change alerts, in the App Group).
    static func fill(_ original: UNNotificationContent) -> UNNotificationContent {
        let shared = PushShared.current
        let detail = PhoneNotice.alertDetail(in: shared.defaults)
        guard detail == .show else { return original }
        let key = (try? shared.deviceKey(installation: PhoneNotice.keySlot)) ?? nil
        guard let filled = PhoneNotice.open(original.userInfo, key: key, detail: detail),
              let content = original.mutableCopy() as? UNMutableNotificationContent
        else { return original }
        content.title = filled.title
        content.body = filled.body
        content.categoryIdentifier = filled.categoryIdentifier
        content.threadIdentifier = PhoneNotice.threadID
        return content
    }
}
