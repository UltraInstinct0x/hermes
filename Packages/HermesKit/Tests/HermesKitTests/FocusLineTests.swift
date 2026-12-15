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
}
