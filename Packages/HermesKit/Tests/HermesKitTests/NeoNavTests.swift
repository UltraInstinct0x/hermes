import Foundation
import Testing
@testable import HermesKit

@Suite("Neo nav pins")
struct NeoNavPinsTests {
    @Test func defaultsFollowTheDesign() {
        let pins = NeoNavPins()
        #expect(pins.destination(for: .one, botMode: true) == .chats)
        #expect(pins.destination(for: .two, botMode: true) == .tasks)
        #expect(pins.destination(for: .three, botMode: true) == .projects)
        #expect(pins.destination(for: .four, botMode: true) == .needsYou)
        // Without Bot Mode slot 2's only place is Routines.
        #expect(pins.destination(for: .two, botMode: false) == .routines)
    }

    @Test func eachSlotOffersItsOwnPlaces() {
        #expect(NeoNavPins.options(for: .one, botMode: true) == [.chats, .bots])
        #expect(NeoNavPins.options(for: .two, botMode: true) == [.tasks, .routines])
        #expect(NeoNavPins.options(for: .three, botMode: true) == [.board, .projects, .skills])
        #expect(NeoNavPins.options(for: .four, botMode: true) == [.needsYou])
        for slot in NeoNavSlot.allCases {
            for option in NeoNavPins.options(for: slot, botMode: true) {
                #expect(option.slot == slot)
            }
        }
    }

    @Test func withoutBotModeItsPlacesLeave() {
        #expect(NeoNavPins.options(for: .one, botMode: false) == [.chats])
        #expect(NeoNavPins.options(for: .two, botMode: false) == [.routines])
        #expect(NeoNavPins.options(for: .three, botMode: false) == [.projects, .skills])
    }

    @Test func aPinChangesWhatATapOpens() {
        var pins = NeoNavPins()
        pins.pin(.board)
        #expect(pins.destination(for: .three, botMode: true) == .board)
        pins.pin(.skills)
        #expect(pins.destination(for: .three, botMode: true) == .skills)
        pins.pin(.bots)
        pins.pin(.routines)
        #expect(pins.destination(for: .one, botMode: true) == .bots)
        #expect(pins.destination(for: .two, botMode: true) == .routines)
        // Other slots keep theirs.
        #expect(pins.destination(for: .three, botMode: true) == .skills)
    }

    @Test func needsYouTakesNoPin() {
        var pins = NeoNavPins()
        pins.pin(.needsYou)
        #expect(pins.picks.isEmpty)
        #expect(pins.destination(for: .four, botMode: true) == .needsYou)
    }

    @Test func aBotModePinFallsBackAndComesBack() {
        var pins = NeoNavPins()
        pins.pin(.bots)
        pins.pin(.tasks)
        pins.pin(.board)
        #expect(pins.destination(for: .one, botMode: false) == .chats)
        #expect(pins.destination(for: .two, botMode: false) == .routines)
        #expect(pins.destination(for: .three, botMode: false) == .projects)
        // Not erased: Bot Mode back, the pins are back.
        #expect(pins.picks[1] == "bots")
        #expect(pins.destination(for: .one, botMode: true) == .bots)
        #expect(pins.destination(for: .two, botMode: true) == .tasks)
        #expect(pins.destination(for: .three, botMode: true) == .board)
    }

    @Test func aPlaceThisBuildDoesNotKnowFallsBackAndIsKept() {
        let pins = NeoNavPins(picks: [3: "library"])
        #expect(pins.destination(for: .three, botMode: true) == .projects)
        #expect(pins.picks[3] == "library")
    }

    @Test func aSlotWithOnePlaceOffersNoChoice() {
        #expect(NeoNavPins.offersChoice(.one, botMode: true))
        #expect(NeoNavPins.offersChoice(.two, botMode: true))
        #expect(NeoNavPins.offersChoice(.three, botMode: true))
        #expect(!NeoNavPins.offersChoice(.four, botMode: true))
        #expect(!NeoNavPins.offersChoice(.one, botMode: false))
        #expect(!NeoNavPins.offersChoice(.two, botMode: false))
        #expect(NeoNavPins.offersChoice(.three, botMode: false))
    }

    @Test func theHoldHintShowsOnce() {
        var pins = NeoNavPins()
        #expect(pins.showsHoldHint(botMode: true))
        #expect(pins.showsHoldHint(botMode: false))
        pins.holdHintSeen()
        #expect(!pins.showsHoldHint(botMode: true))
    }

    @Test func pinsAndTheHintSurviveARelaunch() throws {
        let suite = "NeoNavPinsTests.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        #expect(NeoNavPinStore.load(from: defaults) == NeoNavPins())
        var pins = NeoNavPins()
        pins.pin(.board)
        pins.pin(.bots)
        pins.holdHintSeen()
        NeoNavPinStore.save(pins, to: defaults)
        let loaded = NeoNavPinStore.load(from: defaults)
        #expect(loaded == pins)
        #expect(loaded.destination(for: .three, botMode: true) == .board)
        #expect(!loaded.showsHoldHint(botMode: true))
    }

    @Test func damagedStorageStartsFresh() throws {
        let suite = "NeoNavPinsTests.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        defaults.set(Data("not json".utf8), forKey: NeoNavPinStore.key)
        #expect(NeoNavPinStore.load(from: defaults) == NeoNavPins())
    }
}

@Suite("Neo nav place")
struct NeoNavPlaceTests {
    @Test func theListIsSlotOne() {
        #expect(NeoNavPlace.slot(selection: .feed, showsDetail: false) == .one)
        #expect(NeoNavPlace.destination(selection: .feed, mode: .chats, showsDetail: false) == .chats)
        #expect(NeoNavPlace.destination(selection: nil, mode: .bots, showsDetail: false) == .bots)
    }

    @Test func everyScreenHasAnOwningSlot() {
        let cases: [(SidebarItem?, NeoNavSlot)] = [
            (nil, .one), (.session("s"), .one), (.bot("ada"), .one), (.group("r"), .one),
            (.feed, .two), (.tasks, .two),
            (.allProjects, .three), (.project("p"), .three), (.board("p"), .three), (.skills, .three),
            (.needsYou, .four),
        ]
        for (selection, slot) in cases {
            #expect(NeoNavPlace.slot(selection: selection, showsDetail: true) == slot)
        }
    }

    @Test func aChatFromAProjectIsTheProjectsSlot() {
        #expect(NeoNavPlace.slot(selection: .session("s"), showsDetail: true, parentProject: "p") == .three)
        #expect(NeoNavPlace.slot(selection: nil, showsDetail: true, parentProject: "p") == .three)
    }

    @Test func rootsAreTheirPlacesAndPagesUnderThemAreNot() {
        #expect(NeoNavPlace.destination(selection: .feed, mode: .chats, showsDetail: true) == .tasks)
        #expect(NeoNavPlace.destination(selection: .tasks, mode: .chats, showsDetail: true) == .routines)
        #expect(NeoNavPlace.destination(selection: .board("p"), mode: .chats, showsDetail: true) == .board)
        #expect(NeoNavPlace.destination(selection: .allProjects, mode: .chats, showsDetail: true) == .projects)
        #expect(NeoNavPlace.destination(selection: .skills, mode: .chats, showsDetail: true) == .skills)
        #expect(NeoNavPlace.destination(selection: .needsYou, mode: .chats, showsDetail: true) == .needsYou)
        #expect(NeoNavPlace.destination(selection: .session("s"), mode: .chats, showsDetail: true) == nil)
        #expect(NeoNavPlace.destination(selection: .project("p"), mode: .chats, showsDetail: true) == nil)
        // The All Bots grid is pushed over the Bots list.
        #expect(NeoNavPlace.destination(selection: nil, mode: .bots, showsDetail: true) == nil)
    }
}

@Suite("Neo nav board")
struct NeoNavBoardTests {
    @Test func theLastBoardWhileItsProjectIsListed() {
        #expect(NeoNavBoard.project(lastUsed: "p", listed: { $0 == "p" }) == "p")
        #expect(NeoNavBoard.project(lastUsed: "gone", listed: { $0 == "p" }) == nil)
        #expect(NeoNavBoard.project(lastUsed: nil, listed: { _ in true }) == nil)
    }
}
