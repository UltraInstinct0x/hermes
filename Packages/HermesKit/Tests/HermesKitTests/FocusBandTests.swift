import CoreGraphics
import HermesKit
import Testing

struct FocusBandTests {
    private func card(_ y: CGFloat, height: CGFloat = 200, x: CGFloat = 0) -> CGRect {
        CGRect(x: x, y: y, width: 340, height: height)
    }

    @Test func theCardTheBandCrossesMostIsInFocus() {
        // The band runs from 300 to 550 in a 1000pt view.
        let frames = ["a": card(20), "b": card(232), "c": card(444)]
        #expect(FocusBand.focused(frames: frames, visibleHeight: 1000) == ["b"])
    }

    @Test func theCardsBesideItInItsGridRowShareFocus() {
        let frames = ["a": card(240), "b": card(240, height: 120, x: 352), "c": card(452)]
        #expect(FocusBand.focused(frames: frames, visibleHeight: 1000) == ["a", "b"])
    }

    @Test func aFocusedCardKeepsFocusWhileItStillCoversHalfAsMuch() {
        // a covers 300…400 (100), b covers 412…550 (138): a keeps focus.
        let frames = ["a": card(200), "b": card(412)]
        #expect(FocusBand.focused(frames: frames, visibleHeight: 1000, current: ["a"]) == ["a"])
        // a covers 300…330 (30): b takes it.
        let later = ["a": card(130), "b": card(342)]
        #expect(FocusBand.focused(frames: later, visibleHeight: 1000, current: ["a"]) == ["b"])
    }

    @Test func aShortListFocusesTheCardNearestTheBand() {
        let frames = ["a": card(20, height: 100), "b": card(132, height: 100)]
        #expect(FocusBand.focused(frames: frames, visibleHeight: 1000) == ["b"])
    }

    @Test func cardsOutOfViewAreNeverInFocus() {
        let frames = ["gone": card(-400), "below": card(1200)]
        #expect(FocusBand.focused(frames: frames, visibleHeight: 1000).isEmpty)
        #expect(FocusBand.focused(frames: ["a": card(0)], visibleHeight: 0).isEmpty)
    }
}
