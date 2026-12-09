import SwiftUI
#if os(iOS)
import HermesActivityKit

enum NeoRequestLinks {
    static func open(_ url: URL, router: WindowRouter) -> Bool {
        // The Shortcuts app's answer to a run a Bot asked for (docs/neo-phone.md §2).
        if NeoPhone.shared.open(url) { return true }
        guard let link = ActivityLink(url: url) else { return false }
        let window = router.windowID
        if router.sheet != nil {
            router.afterDismiss = { NeoBox.shared.openRequestLink(link, window: window) }
            router.sheet = nil
        } else {
            NeoBox.shared.openRequestLink(link, window: window)
        }
        return true
    }
}
#endif
