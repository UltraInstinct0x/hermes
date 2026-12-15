import CoreGraphics
import Testing
@testable import HermesKit

struct FocusLineTests {
    @Test func theLineSitsInTheAreaBetweenTheHeaderAndTheComposer() {
        let line = FocusLine.line(containerHeight: 1000, topInset: 100, bottomInset: 100, distanceToEnd: 500)
        #expect(line == 100 + 800 * FocusLine.fraction)
    }

    @Test func atTheEndTheLineDropsToTheBottomOfTheVisibleArea() {
        #expect(FocusLine.line(containerHeight: 1000, topInset: 100, bottomInset: 100, distanceToEnd: 0) == 900)
        #expect(FocusLine.line(containerHeight: 1000, topInset: 100, bottomInset: 100, distanceToEnd: -40) == 900)
    }

    @Test func aCardOpensWhenItsTopCrossesTheLine() {
        #expect(FocusLine.isOpen(false, wasReached: false, top: 390, line: 400, collapseBelow: false))
    }

    @Test func aCardClosedByHandStaysClosedWhileItStaysAboveTheLine() {
        #expect(!FocusLine.isOpen(false, wasReached: true, top: 100, line: 400, collapseBelow: false))
    }

    @Test func aCardBelowTheLineClosesOnTheFirstLookOrWhenScrollingBackUp() {
        #expect(!FocusLine.isOpen(true, wasReached: nil, top: 600, line: 400, collapseBelow: false))
        #expect(!FocusLine.isOpen(true, wasReached: true, top: 600, line: 400, collapseBelow: true))
    }

    @Test func aCardBelowTheLineKeepsItsStateWhileScrollingDown() {
        #expect(FocusLine.isOpen(true, wasReached: false, top: 600, line: 400, collapseBelow: false))
    }

    @Test func aCardAlreadyAboveTheLineOnTheFirstLookKeepsItsState() {
        #expect(FocusLine.isOpen(true, wasReached: nil, top: -300, line: 400, collapseBelow: false))
    }

    @Test func onlyASlowScrollCountsAsSettling() {
        #expect(FocusLine.isSlow(speed: 120))
        #expect(FocusLine.isSlow(speed: -120))
        #expect(!FocusLine.isSlow(speed: 1500))
    }

    @Test func onlyScrollingBackUpClosesAndNeverAtTheEnd() {
        #expect(FocusLine.scrolledUp(from: nil, to: 0, distanceToEnd: 500))
        #expect(FocusLine.scrolledUp(from: 300, to: 200, distanceToEnd: 500))
        #expect(!FocusLine.scrolledUp(from: 200, to: 300, distanceToEnd: 500))
        // However slow: each settle moves the baseline, so even half a point counts.
        #expect(FocusLine.scrolledUp(from: 300, to: 299.5, distanceToEnd: 500))
        #expect(!FocusLine.scrolledUp(from: 300, to: 300, distanceToEnd: 500))
        // Content closing at the end pulls the offset back; that isn't the person scrolling up.
        #expect(!FocusLine.scrolledUp(from: 300, to: 200, distanceToEnd: 0))
    }

    @Test func onlyWhatsOutOfSightBelowCloses() {
        #expect(FocusLine.collapses(top: 900, visibleBottom: 800, scrolledUp: true))
        #expect(!FocusLine.collapses(top: 600, visibleBottom: 800, scrolledUp: true))
        #expect(!FocusLine.collapses(top: 900, visibleBottom: 800, scrolledUp: false))
    }

    @Test func whatsOutOfSightAboveCloses() {
        #expect(FocusLine.collapsesAbove(bottom: 40, visibleTop: 44))
        #expect(!FocusLine.collapsesAbove(bottom: 60, visibleTop: 44))
    }

    @Test func closingAboveMovesTheScrollByWhatClosed() {
        #expect(FocusLine.offsetAfterClosingAbove(offset: 900, heightBefore: 3000, heightAfter: 2760) == 660)
        #expect(FocusLine.offsetAfterClosingAbove(offset: 100, heightBefore: 3000, heightAfter: 2700) == 0)
        #expect(FocusLine.offsetAfterClosingAbove(offset: 900, heightBefore: 3000, heightAfter: 3100) == 900)
    }
}
