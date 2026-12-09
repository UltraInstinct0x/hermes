import SwiftUI
#if os(iOS)
import UIKit
#endif

/// Tasks, Routines and Needs You (`docs/neo-interface.md`, Titles and scroll): each opens where it
/// was left, with the large title that collapses into the bar as it scrolls, the same on all three.
///
/// On iPhone the three are one page: the split view's detail, whose content the selection swaps
/// (`DetailView`). The page's navigation item and bar are shared, so a screen that set no title mode
/// kept the last screen's (a chat's small title, All Bots' large one), and the bar stayed as the last
/// screen's scroll left it: a small title over a screen at its top, or a large bar with the small
/// title and an empty band under it. Each screen now sets its mode, and on appearing its scroll view
/// goes back to where it was left, which lays the bar out for it, as a person's scroll would.
struct NeoPlaceScroll: ViewModifier {
    /// The screen and its gateway: a place's offset is its own.
    let key: String

    /// Until the screen is back where it was, the new scroll view's own start (at the top) isn't
    /// where the person left it.
    @State private var reopened = false
    #if os(iOS)
    @State private var anchor = NeoScreenAnchor()
    #endif

    func body(content: Content) -> some View {
        content
            #if os(iOS)
            .toolbarTitleDisplayMode(.large)
            .background(NeoScreenAnchor.Probe(anchor: anchor).accessibilityHidden(true))
            #endif
            // Kept when a scroll comes to rest; the scroll view's own start on appearing never
            // overwrites it.
            .onScrollPhaseChange { _, phase, context in
                guard reopened, phase == .idle else { return }
                let geometry = context.geometry
                NeoScrollOffsets.remember(geometry.contentOffset.y + geometry.contentInsets.top, for: key)
            }
            .task { await reopen() }
    }

    /// Where it was left, once the rows are laid out.
    private func reopen() async {
        await NextFrame.wait()
        await NextFrame.wait()
        #if os(iOS)
        await anchor.scroll(to: NeoScrollOffsets.offset(for: key))
        #endif
        reopened = true
    }
}

#if os(iOS)
/// The screen's own scroll view, found from a view inside the screen, and only while no page is
/// pushed over it.
@MainActor
final class NeoScreenAnchor {
    fileprivate weak var view: UIView?

    /// Puts the scroll view `distance` below its top. At the top it is pulled past it for a frame
    /// and put back, so a bar left small by the last screen opens its large title; further down
    /// it is placed twice, a frame apart, as the bar settles and the inset with it.
    func scroll(to distance: CGFloat) async {
        guard let scroll = screenScrollView() else { return }
        if distance > 0 {
            place(scroll, at: distance)
            await NextFrame.wait()
            place(scroll, at: distance)
        } else {
            guard abs(scroll.contentOffset.y + scroll.adjustedContentInset.top) < 1 else { return }
            place(scroll, at: -Self.pull)
            await NextFrame.wait()
            place(scroll, at: 0)
        }
    }

    /// More than a large title's height at any text size, so the bar opens it all the way.
    private static let pull: CGFloat = 120

    private func place(_ scroll: UIScrollView, at distance: CGFloat) {
        let top = -scroll.adjustedContentInset.top
        let bottom = max(top, scroll.contentSize.height + scroll.adjustedContentInset.bottom - scroll.bounds.height)
        let y = distance < 0 ? top + distance : min(top + distance, bottom)
        scroll.setContentOffset(CGPoint(x: scroll.contentOffset.x, y: y), animated: false)
    }

    private func screenScrollView() -> UIScrollView? {
        var responder: UIResponder? = view
        while let next = responder, !(next is UIViewController) { responder = next.next }
        guard let screen = responder as? UIViewController, let root = screen.view,
              screen.navigationController?.topViewController === screen else { return nil }
        return Self.tallestScrollView(in: root)
    }

    /// The tallest vertical scroll view on the screen: its list, never a row of chips.
    private static func tallestScrollView(in root: UIView) -> UIScrollView? {
        var best: UIScrollView?
        var queue = [root]
        while !queue.isEmpty {
            let next = queue.removeFirst()
            if let scroll = next as? UIScrollView, scroll.alwaysBounceVertical || scroll.contentSize.height > scroll.bounds.height,
               scroll.bounds.height > (best?.bounds.height ?? 0) {
                best = scroll
            }
            queue.append(contentsOf: next.subviews)
        }
        return best
    }

    struct Probe: UIViewRepresentable {
        let anchor: NeoScreenAnchor

        func makeUIView(context: Context) -> UIView {
            let view = UIView()
            view.isUserInteractionEnabled = false
            anchor.view = view
            return view
        }

        func updateUIView(_ uiView: UIView, context: Context) {}
    }
}
#endif

/// Each place's offset while the app runs. Not stored: a new launch opens at the top.
@MainActor
enum NeoScrollOffsets {
    private static var offsets: [String: CGFloat] = [:]

    static func offset(for key: String) -> CGFloat { offsets[key] ?? 0 }

    static func remember(_ offset: CGFloat, for key: String) {
        offsets[key] = max(0, offset)
    }
}

extension NextFrame {
    /// Returns on the next frame.
    @MainActor static func wait() async {
        await withCheckedContinuation { continuation in
            run { continuation.resume() }
        }
    }
}

extension View {
    /// The place's own scroll position and the large title that follows it (`NeoPlaceScroll`).
    func neoPlaceScroll(_ key: String) -> some View {
        modifier(NeoPlaceScroll(key: key))
    }
}
