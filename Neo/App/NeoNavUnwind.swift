import SwiftUI
#if os(iOS)
import UIKit
#endif

/// Opening a place from a page pushed over a screen (a run's detail over Tasks, Routines over Tasks,
/// a job's runs or Past runs over Routines) on iPhone (`docs/neo-tasks.md` §4, §10). A compact
/// window has one navigation stack: the selection replaces the screen the list opened, but pages
/// that screen pushed stay on top of it, so the chat opened behind them.
///
/// The pages go first, through the screens' own state (`neoNavUnwinds`), without a slide; the place
/// opens once the stack is back to the screen and still. Selecting while a pop was under way, or
/// after the stack was popped under SwiftUI with a page's state still set, opened the chat twice,
/// one copy over the other. The nav's slots go back the same way. Wider windows and the Mac open
/// the place at once.
enum NeoNavUnwind {
    static func open(_ action: @escaping @MainActor () -> Void) {
        #if os(iOS)
        guard let window = activeWindow, NeoNavStack.isNested(in: window) else {
            action()
            return
        }
        withTransaction(still) { NeoNavUnwindRequests.shared.count += 1 }
        open(action, in: window, framesLeft: 60)
        #else
        action()
        #endif
    }

    private static var still: Transaction {
        var transaction = Transaction(animation: nil)
        transaction.disablesAnimations = true
        return transaction
    }

    #if os(iOS)
    /// Waits for SwiftUI to pop the pages, then opens the place. A pop can still slide when a
    /// sheet has just closed (Past runs in a Bot's Routines sheet); the stack lists the screen from
    /// its start, so the place waits for its end too, or it opened twice, one copy over the other.
    /// Pages no screen clears (a Board over its project) are popped in UIKit after a few frames,
    /// as the back button's menu would.
    private static func open(_ action: @escaping @MainActor () -> Void, in window: UIWindow, framesLeft: Int) {
        NextFrame.run {
            let moving = NeoNavStack.isMoving(in: window)
            if framesLeft > 0, moving || NeoNavStack.isNested(in: window) {
                if !moving, framesLeft <= 60 - 3 { _ = NeoNavStack.popToScreen(in: window) }
                open(action, in: window, framesLeft: framesLeft - 1)
                return
            }
            withTransaction(still) { action() }
        }
    }

    /// The window in front: the one a tap came from, or the one a sheet just closed over.
    private static var activeWindow: UIWindow? {
        let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
        let active = scenes.filter { $0.activationState == .foregroundActive }
        return active.flatMap(\.windows).first(where: \.isKeyWindow) ?? active.first?.keyWindow
    }
    #endif
}

/// Counts the asks to go back to the screen; the screens that push pages watch it.
@MainActor @Observable
final class NeoNavUnwindRequests {
    static let shared = NeoNavUnwindRequests()
    fileprivate(set) var count = 0
}

extension View {
    /// Clears the state that pushes this screen's pages when something opens from one of them
    /// (`NeoNavUnwind`).
    func neoNavUnwinds(_ clear: @escaping () -> Void) -> some View {
        onChange(of: NeoNavUnwindRequests.shared.count) {
            var transaction = Transaction(animation: nil)
            transaction.disablesAnimations = true
            withTransaction(transaction) { clear() }
        }
    }
}
