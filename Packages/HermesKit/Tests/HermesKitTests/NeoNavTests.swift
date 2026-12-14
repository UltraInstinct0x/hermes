import Foundation
import Testing
@testable import HermesKit

@Suite("Neo nav pins")
struct NeoNavPinsTests {
    @Test func defaultsFollowTheDesign() {
        let pins = NeoNavPins()
        #expect(pins.destination(for: .one, botMode: true) == .bots)
        #expect(pins.destination(for: .two, botMode: true) == .tasks)
        #expect(pins.destination(for: .three, botMode: true) == .library)
        #expect(pins.destination(for: .four, botMode: true) == .needsYou)
        // Without Bot Mode slot 2's only place is Routines; Library stays, saying what it needs.
        #expect(pins.destination(for: .two, botMode: false) == .routines)
        #expect(pins.destination(for: .three, botMode: false) == .library)
    }

    @Test func eachSlotOffersItsOwnPlaces() {
        #expect(NeoNavPins.options(for: .one, botMode: true) == [.chats, .bots])
        #expect(NeoNavPins.options(for: .two, botMode: true) == [.tasks, .routines])
        #expect(NeoNavPins.options(for: .three, botMode: true) == [.library, .board, .projects, .skills])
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
        #expect(NeoNavPins.options(for: .three, botMode: false) == [.library, .projects, .skills])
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
        #expect(pins.destination(for: .three, botMode: false) == .library)
        // Not erased: Bot Mode back, the pins are back.
        #expect(pins.picks[1] == "bots")
        #expect(pins.destination(for: .one, botMode: true) == .bots)
        #expect(pins.destination(for: .two, botMode: true) == .tasks)
        #expect(pins.destination(for: .three, botMode: true) == .board)
    }

    @Test func aPlaceThisBuildDoesNotKnowFallsBackAndIsKept() {
        let pins = NeoNavPins(picks: [3: "atlas"])
        #expect(pins.destination(for: .three, botMode: true) == .library)
        #expect(pins.picks[3] == "atlas")
    }

    @Test func projectsPinnedStaysPinned() {
        // A person who pinned Projects before Library came keeps it; only unpinned slots move.
        var pins = NeoNavPins()
        pins.pin(.projects)
        #expect(pins.destination(for: .three, botMode: true) == .projects)
        pins.pin(.library)
        #expect(pins.destination(for: .three, botMode: true) == .library)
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
    }

    @Test func everyScreenHasAnOwningSlot() {
        let cases: [(SidebarItem?, NeoNavSlot)] = [
            (nil, .one), (.session("s"), .one), (.bot("ada"), .one), (.group("r"), .one),
            (.feed, .two), (.tasks, .two),
            (.library, .three), (.allProjects, .three), (.project("p"), .three), (.board("p"), .three), (.skills, .three),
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
}

@Suite("Neo nav board")
struct NeoNavBoardTests {
    @Test func theLastBoardWhileItsProjectIsListed() {
        #expect(NeoNavBoard.project(lastUsed: "p", listed: { $0 == "p" }) == "p")
        // No board used yet, or its project gone: the gateway's default board, not Projects.
        #expect(NeoNavBoard.project(lastUsed: "gone", listed: { $0 == "p" }) == "board:default")
        #expect(NeoNavBoard.project(lastUsed: nil, listed: { _ in true }) == "board:default")
        // A board no project owns, used last, opens again.
        #expect(NeoNavBoard.project(lastUsed: "board:ops", listed: { _ in false }) == "board:ops")
        #expect(NeoNavStacks.rootSelection(for: .board, lastBoard: NeoNavBoard.project(lastUsed: nil, listed: { _ in false })) == .board("board:default"))
    }

    @Test func boardAddresses() {
        #expect(BoardAddress.slug("board:default") == "default")
        #expect(BoardAddress.slug("p_123") == nil)
        #expect(BoardAddress.slug("board:") == nil)
        #expect(BoardAddress.of(board: BoardInfo(slug: "default")) == "board:default")
        #expect(BoardAddress.of(board: BoardInfo(slug: "app", projectID: "p_app")) == "p_app")
    }

    @Test func standaloneBoardRowsExcludeTheDefaultAndProjectBoards() {
        let saiyan = BoardInfo(slug: "saiyan", name: "Saiyan")
        let ops = BoardInfo(slug: "ops")
        #expect(NeoNavBoard.additionalStandaloneBoards([
            BoardInfo(slug: "default"), BoardInfo(slug: "app", projectID: "p_app"), saiyan, ops,
        ]) == [saiyan, ops])
    }

    @Test func inspectingATasksCardUsesItsSecondaryBoardRatherThanItsProject() throws {
        let card = TaskFeedEntry.CardRef(board: "app-backlog", id: "t_12", projectID: "p_app")
        let projectID = try #require(card.projectID)
        #expect(BoardAddress.cardTarget(boardSlug: card.board, projectID: projectID, primaryBoardSlug: "app") == "board:app-backlog")
        #expect(BoardAddress.cardTarget(boardSlug: nil, projectID: projectID, primaryBoardSlug: "app") == "p_app")
        #expect(BoardAddress.cardTarget(boardSlug: "", projectID: projectID, primaryBoardSlug: "app") == "p_app")
        #expect(BoardAddress.cardTarget(boardSlug: card.board, projectID: projectID, primaryBoardSlug: nil) == "board:app-backlog")
    }

    @Test func inspectingATasksCardOnThePrimaryBoardKeepsTheProjectBackDestination() throws {
        let card = TaskFeedEntry.CardRef(board: "app", id: "t_12", projectID: "p_app")
        let projectID = try #require(card.projectID)
        let boards = [BoardInfo(slug: "app-backlog", projectID: projectID), BoardInfo(slug: "app", projectID: projectID)]
        let primary = BoardAddress.projectBoard(in: boards, projectID: projectID, rememberedSlug: "removed", projectBoardSlug: "app")
        let address = BoardAddress.cardTarget(boardSlug: card.board, projectID: projectID, primaryBoardSlug: primary?.slug)
        let route = DetailRoute(selection: .board(address), mode: .chats, hasBotMode: true)
        #expect(BoardAddress.slug(address) == nil)
        #expect(route.backSelection == .project(projectID))
    }

    @Test func projectBoardResolutionHonorsTheRememberedBoardBeforeTheNamedBoard() {
        let primary = BoardInfo(slug: "app", projectID: "p_app")
        let remembered = BoardInfo(slug: "app-backlog", projectID: "p_app")
        let other = BoardInfo(slug: "other", projectID: "p_other")
        let boards = [primary, remembered, other]
        #expect(BoardAddress.projectBoard(in: boards, projectID: "p_app", rememberedSlug: remembered.slug,
                                          projectBoardSlug: primary.slug) == remembered)
        #expect(BoardAddress.projectBoard(in: boards, projectID: "p_app", rememberedSlug: other.slug,
                                          projectBoardSlug: nil) == primary)
    }

    @Test func switchingBoardsRemembersExactSlugsPerGateway() throws {
        let suite = "NeoBoardSwitcher.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let gateway = UUID()
        let otherGateway = UUID()
        let listed: (String) -> Bool = { $0 == "p_app" }

        NeoNavBoard.remember("p_app", for: gateway, in: defaults)
        NeoNavBoard.remember("board:default", for: otherGateway, in: defaults)

        for board in [
            BoardInfo(slug: "saiyan", name: "Saiyan"),
            BoardInfo(slug: "app", projectID: "p_app"),
            BoardInfo(slug: "app-backlog", projectID: "p_app"),
            BoardInfo(slug: "default"),
        ] {
            let address = "board:\(board.slug)"
            let selection = NeoNavBoard.switchSelection(to: board)
            #expect(selection == .board(address))
            #expect(SidebarItem(storedValue: selection.storedValue) == selection)
            guard case .board(let picked) = selection else { return }
            NeoNavBoard.remember(picked, for: gateway, in: defaults)
            let restored = NeoNavBoard.project(lastUsed: NeoNavBoard.lastUsed(for: gateway, in: defaults), listed: listed)
            #expect(NeoNavStacks.rootSelection(for: .board, lastBoard: restored) == selection)
            #expect(NeoNavBoard.lastUsed(for: otherGateway, in: defaults) == "board:default")
        }
    }

    @Test func macBoardCommandOpensTheSharedPinTargetOutsideAProject() {
        let listed: (String) -> Bool = { $0 == "p_app" }
        let chat = SidebarItem.session("chat")
        #expect(NeoNavBoard.macCommand(selection: chat, currentProject: nil, lastUsed: nil, listed: listed)
                == .board("board:default"))
        #expect(NeoNavBoard.macCommand(selection: chat, currentProject: nil, lastUsed: "board:saiyan", listed: listed)
                == .board("board:saiyan"))
        #expect(NeoNavBoard.macCommand(selection: chat, currentProject: nil, lastUsed: "p_app", listed: listed)
                == .board("p_app"))
        #expect(NeoNavBoard.macCommand(selection: chat, currentProject: nil, lastUsed: "p_gone", listed: listed)
                == .board("board:default"))
    }

    @Test func macBoardCommandReturnsOnlyProjectBoardsToTheirProject() {
        let listed: (String) -> Bool = { _ in true }
        #expect(NeoNavBoard.macCommand(selection: .project("p_app"), currentProject: "p_app", lastUsed: "board:saiyan", listed: listed)
                == .board("p_app"))
        #expect(NeoNavBoard.macCommand(selection: .board("p_app"), currentProject: "p_app", lastUsed: "p_app", listed: listed)
                == .project("p_app"))
        #expect(NeoNavBoard.macCommand(selection: .board("board:app-backlog"), currentProject: "p_app", lastUsed: nil, listed: listed)
                == .project("p_app"))
        #expect(NeoNavBoard.macCommand(selection: .board("board:saiyan"), currentProject: "board:saiyan", lastUsed: nil, listed: listed)
                == .board("board:saiyan"))
    }
}
