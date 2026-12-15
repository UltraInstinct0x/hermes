import Foundation
import Testing
@testable import HermesKit

@Suite("Neo nav stacks")
struct NeoNavStacksTests {
    /// Tasks, Projects and Needs You pinned (Library has its own tests below).
    private func root(_ slot: NeoNavSlot) -> SidebarItem? {
        switch slot {
        case .one: nil
        case .two: .feed
        case .three: .allProjects
        case .four: .needsYou
        }
    }

    /// The default pins' roots: slot 3 opens Library.
    private func libraryRoot(_ slot: NeoNavSlot) -> SidebarItem? {
        slot == .three ? .library : root(slot)
    }

    @Test func libraryIsSlotThreesRoot() {
        var stacks = NeoNavStacks()
        stacks.show(.library, parentProject: nil, root: libraryRoot)
        #expect(stacks.current == .three)
        #expect(stacks.page == nil)
        #expect(NeoNavStacks.rootSelection(for: .library, lastBoard: "p") == .library)
    }

    @Test func aProjectBoardAndUnpinnedSkillsKeepTheComposer() {
        var stacks = NeoNavStacks()
        stacks.show(.project("p"), parentProject: nil, root: root)
        #expect(stacks.page?.showsGlobalComposer == true)
        stacks.reselected(.board("p"), parentProject: nil)
        #expect(stacks.page?.selection == .board("p"))
        #expect(stacks.page?.showsGlobalComposer == true)
        stacks.reselected(.project("p"), parentProject: nil)
        #expect(stacks.page?.showsGlobalComposer == true)

        stacks.show(.skills, parentProject: nil, root: libraryRoot)
        #expect(stacks.current == .three)
        #expect(stacks.page?.showsGlobalComposer == true)
    }

    @Test func pushedTasksKeepsTheComposerWithRoutinesPinned() {
        var stacks = NeoNavStacks()
        stacks.show(.feed, parentProject: nil) { $0 == .two ? .tasks : root($0) }
        #expect(stacks.current == .two)
        #expect(stacks.page?.selection == .feed)
        #expect(stacks.page?.showsGlobalComposer == true)
        stacks.popped()
        #expect(stacks.page == nil)
    }

    @Test func allBotsReturnsToHomeWithoutPushingADuplicate() {
        var stacks = NeoNavStacks()
        stacks.show(nil, parentProject: nil, slotOneIsHome: true, root: root)
        #expect(stacks.page == nil)
        stacks.show(.library, parentProject: nil, root: libraryRoot)
        stacks.show(nil, parentProject: nil, slotOneIsHome: true, root: root)
        #expect(stacks.current == .one)
        #expect(stacks.page == nil)

        stacks.show(nil, parentProject: nil, root: root)
        #expect(stacks.page == .init(selection: nil))
    }

    @Test func pinRestoringBotsSelectionDoesNotInvalidatePendingBoardNavigation() {
        let pins = NeoNavPins()
        var stacks = NeoNavStacks()
        var navigation = CompactNavigation()
        let chatsSelection = SidebarItem.session("last-chat")
        let botsSelection = SidebarItem.bot("ada")
        #expect(pins.listMode(botMode: true) == .bots)
        #expect(stacks.current == .one)
        #expect(stacks.page == nil)

        navigation.selectionChanged(to: chatsSelection, keepsPlace: true)
        let source = navigation
        navigation.selectionChanged(to: botsSelection, keepsPlace: true)
        stacks.reselected(botsSelection, parentProject: navigation.parentProject)

        #expect(navigation.hasSamePresentationRequests(as: source))
        let board = SidebarItem.board("p")
        navigation.selectionChanged(to: board, keepsPlace: false)
        stacks.show(board, parentProject: navigation.parentProject, root: root)
        #expect(stacks.current == .three)
        #expect(stacks.page == .init(selection: board))
        #expect(!navigation.hasSamePresentationRequests(as: source))

        let opened = navigation
        navigation.dismiss()
        #expect(!navigation.hasSamePresentationRequests(as: opened))
    }

    @Test func aChatLibraryOpensStaysOverLibrary() {
        var stacks = NeoNavStacks()
        stacks.show(.library, parentProject: nil, root: libraryRoot)
        stacks.expectChat(over: .three)
        #expect(stacks.slot(for: .session("c"), parentProject: nil) == .three)
        stacks.show(.session("c"), parentProject: nil, root: libraryRoot)
        #expect(stacks.current == .three)
        #expect(stacks.page == .init(selection: .session("c"), over: .three))
        #expect(stacks.pendingOver == nil)
        // A Bot's chat too, and the page follows its chat while it stays there.
        stacks.reselected(.session("c2"), parentProject: nil)
        #expect(stacks.page == .init(selection: .session("c2"), over: .three))
        // Back: Library's root again.
        stacks.popped()
        #expect(stacks.current == .three)
        #expect(stacks.page == nil)
    }

    @Test func aChatFromTheListAfterwardsIsSlotOnes() {
        var stacks = NeoNavStacks()
        stacks.expectChat(over: .three)
        stacks.show(.session("c"), parentProject: nil, root: libraryRoot)
        #expect(stacks.current == .three)
        // Nothing pending now: the next chat goes where it belongs.
        stacks.show(.session("d"), parentProject: nil, root: libraryRoot)
        #expect(stacks.current == .one)
        #expect(stacks.page == .init(selection: .session("d")))
    }

    @Test func somethingElsePickedClearsTheWait() {
        var stacks = NeoNavStacks()
        stacks.expectChat(over: .three)
        stacks.show(.feed, parentProject: nil, root: libraryRoot)
        #expect(stacks.current == .two)
        #expect(stacks.pendingOver == nil)
        // Over the list is no "over" at all.
        stacks.expectChat(over: .one)
        #expect(stacks.pendingOver == nil)
    }

    @Test func leavingAndComingBackKeepsTheChatOverLibrary() {
        var stacks = NeoNavStacks()
        stacks.show(.library, parentProject: nil, root: libraryRoot)
        stacks.expectChat(over: .three)
        stacks.show(.bot("ada"), parentProject: nil, root: libraryRoot)
        #expect(stacks.page == .init(selection: .bot("ada"), over: .three))
        // To Chats and back: the tap restores the page, which asks for its slot again.
        stacks.showList()
        let tap = stacks.tap(.three)
        guard case .restore(let page) = tap else {
            Issue.record("expected the page to come back")
            return
        }
        #expect(page.over == .three)
        stacks.expectChat(over: page.over)
        stacks.show(page.restoredSelection, parentProject: nil, root: libraryRoot)
        #expect(stacks.current == .three)
        #expect(stacks.page == .init(selection: .bot("ada"), over: .three))
    }

    @Test func aProjectsChatIsNeverOverLibrary() {
        var stacks = NeoNavStacks()
        stacks.expectChat(over: .three)
        stacks.show(.session("c"), parentProject: "p", root: libraryRoot)
        #expect(stacks.page == .init(selection: .session("c"), parentProject: "p"))
    }

    @Test func startsOnTheListWithNothingOverIt() {
        let stacks = NeoNavStacks()
        #expect(stacks.current == .one)
        #expect(stacks.page == nil)
        #expect(!stacks.showsDetail)
    }

    @Test func aChatPushesOverTheList() {
        var stacks = NeoNavStacks()
        stacks.show(.session("a"), parentProject: nil, root: root)
        #expect(stacks.current == .one)
        #expect(stacks.page == .init(selection: .session("a")))
        #expect(stacks.showsDetail)
    }

    @Test func aPinnedPlaceIsItsSlotsRootWithNothingOverIt() {
        var stacks = NeoNavStacks()
        stacks.show(.feed, parentProject: nil, root: root)
        #expect(stacks.current == .two)
        #expect(stacks.page == nil)
        // The root of every slot but the list is the selected screen itself.
        #expect(stacks.showsDetail)
    }

    @Test func aPlaceTheSlotDoesNotPinPushesOverItsRoot() {
        var stacks = NeoNavStacks()
        stacks.show(.skills, parentProject: nil, root: root)
        #expect(stacks.current == .three)
        #expect(stacks.page == .init(selection: .skills))
        stacks.show(.project("p"), parentProject: nil, root: root)
        #expect(stacks.page == .init(selection: .project("p")))
    }

    @Test func aChatFromAProjectStaysInSlotThree() {
        var stacks = NeoNavStacks()
        stacks.show(.project("p"), parentProject: nil, root: root)
        stacks.show(.session("c"), parentProject: "p", root: root)
        #expect(stacks.current == .three)
        #expect(stacks.page == .init(selection: .session("c"), parentProject: "p"))
        // Back to the project's home under it: the page follows.
        stacks.reselected(.project("p"), parentProject: nil)
        #expect(stacks.page == .init(selection: .project("p")))
    }

    @Test func aBotChatFromAProjectStaysInSlotThreeAndRestoresTheProject() throws {
        let bot = SidebarItem.bot("ada")
        var stacks = NeoNavStacks()
        stacks.show(.project("p"), parentProject: nil, root: root)
        stacks.show(bot, parentProject: "p", root: root)
        #expect(stacks.current == .three)
        #expect(stacks.page == .init(selection: bot, parentProject: "p"))

        stacks.show(.feed, parentProject: nil, root: root)
        let page = try #require(stacks.left[.three])
        #expect(stacks.tap(.three) == .restore(page))
        #expect(page.restoredSelection == .project("p"))
        stacks.show(page.restoredSelection, parentProject: nil, root: root)
        #expect(stacks.current == .three)
        #expect(stacks.page == .init(selection: .project("p")))
    }

    @Test func restoringTheSameBotChatFromTheListLeavesTheProject() throws {
        let bot = SidebarItem.bot("ada")
        var stacks = NeoNavStacks()
        var navigation = CompactNavigation()
        var detail = DetailPass()
        stacks.show(bot, parentProject: nil, root: root)
        stacks.show(.project("p"), parentProject: nil, root: root)
        navigation.selectionChanged(to: bot, keepsPlace: false, fromProject: "p")
        stacks.show(bot, parentProject: navigation.parentProject, root: root)
        #expect(stacks.current == .three)

        guard case .restore(let page) = stacks.tap(.one) else {
            Issue.record("The list did not save the Bot Chat")
            return
        }
        let selection = try #require(page.restoredSelection)
        let changesSelection = detail.pick(selection, current: bot)
        #expect(!changesSelection)
        if changesSelection { navigation.selectionChanged(to: selection, keepsPlace: false) }
        navigation.showPickedItem()
        stacks.show(selection, parentProject: navigation.parentProject, root: root)
        #expect(stacks.current == .one)
        #expect(stacks.page == .init(selection: bot))
        #expect(stacks.left[.three]?.restoredSelection == .project("p"))
    }

    @Test func openChatFromTasksLandsInChatsAndSetsNothingAsideInTasks() {
        var stacks = NeoNavStacks()
        stacks.show(.feed, parentProject: nil, root: root)
        stacks.show(.session("run"), parentProject: nil, root: root)
        #expect(stacks.current == .one)
        #expect(stacks.page == .init(selection: .session("run")))
        // Tasks' own pages (the run's detail) stay in its stack; a tap there opens its root.
        #expect(stacks.tap(.two) == .openRoot)
    }

    @Test func leavingASlotSetsItsPageAsideForATapToBringBack() {
        var stacks = NeoNavStacks()
        stacks.show(.session("a"), parentProject: nil, root: root)
        stacks.show(.needsYou, parentProject: nil, root: root)
        #expect(stacks.current == .four)
        #expect(stacks.page == nil)
        #expect(stacks.tap(.one) == .restore(.init(selection: .session("a"))))
        // Coming back clears what was set aside.
        stacks.show(.session("a"), parentProject: nil, root: root)
        #expect(stacks.left[.one] == nil)
        #expect(stacks.tap(.four) == .openRoot)
    }

    @Test func aTapOnTheLitSlotGoesToItsRoot() {
        var stacks = NeoNavStacks()
        stacks.show(.session("a"), parentProject: nil, root: root)
        #expect(stacks.tap(.one) == .toRoot)
        stacks.popped()
        #expect(stacks.page == nil)
        #expect(!stacks.showsDetail)
    }

    @Test func theListComesBackWithNothingSetAside() {
        var stacks = NeoNavStacks()
        stacks.show(.session("a"), parentProject: nil, root: root)
        stacks.show(.feed, parentProject: nil, root: root)
        stacks.showList()
        #expect(stacks.current == .one)
        #expect(stacks.page == nil)
        #expect(stacks.left[.one] == nil)
        #expect(!stacks.showsDetail)
    }

    @Test func aReselectionIntoAnotherSlotLeavesThePageAsItIs() {
        var stacks = NeoNavStacks()
        stacks.show(.session("a"), parentProject: nil, root: root)
        stacks.reselected(.feed, parentProject: nil)
        #expect(stacks.page == .init(selection: .session("a")))
    }

    @Test func aChatOverItsProjectComesBackAsTheProject() {
        #expect(NeoNavStacks.Page(selection: .session("c"), parentProject: "p").restoredSelection == .project("p"))
        #expect(NeoNavStacks.Page(selection: nil, parentProject: "p").restoredSelection == .project("p"))
        #expect(NeoNavStacks.Page(selection: .board("p")).restoredSelection == .board("p"))
        #expect(NeoNavStacks.Page(selection: nil).restoredSelection == nil)
    }

    @Test func eachPinnedPlaceHasItsRoot() {
        #expect(NeoNavStacks.rootSelection(for: .chats, lastBoard: nil) == nil)
        #expect(NeoNavStacks.rootSelection(for: .bots, lastBoard: nil) == nil)
        #expect(NeoNavStacks.rootSelection(for: .tasks, lastBoard: nil) == .feed)
        #expect(NeoNavStacks.rootSelection(for: .routines, lastBoard: nil) == .tasks)
        #expect(NeoNavStacks.rootSelection(for: .projects, lastBoard: nil) == .allProjects)
        #expect(NeoNavStacks.rootSelection(for: .skills, lastBoard: nil) == .skills)
        #expect(NeoNavStacks.rootSelection(for: .needsYou, lastBoard: nil) == .needsYou)
        // A Board pin with no board used yet opens Projects.
        #expect(NeoNavStacks.rootSelection(for: .board, lastBoard: nil) == .allProjects)
        #expect(NeoNavStacks.rootSelection(for: .board, lastBoard: "p") == .board("p"))
    }

    @Test func aPinnedBoardIsTheRootOnlyForItsOwnProject() {
        var stacks = NeoNavStacks()
        let boardRoot: (NeoNavSlot) -> SidebarItem? = { $0 == .three ? .board("p") : root($0) }
        stacks.show(.board("p"), parentProject: nil, root: boardRoot)
        #expect(stacks.page == nil)
        stacks.show(.board("q"), parentProject: nil, root: boardRoot)
        #expect(stacks.page == .init(selection: .board("q")))
    }

    @Test func switchingAProjectBoardToThePinnedBoardKeepsTheProjectPage() {
        let project = SidebarItem.board("p")
        let pinned = SidebarItem.board("board:saiyan")
        let boardRoot: (NeoNavSlot) -> SidebarItem? = { $0 == .three ? pinned : root($0) }
        var stacks = NeoNavStacks()
        var navigation = CompactNavigation()
        stacks.show(project, parentProject: nil, root: boardRoot)
        #expect(stacks.page == .init(selection: project))

        let pushes = navigation.pushes
        navigation.selectionChanged(to: pinned, keepsPlace: true)
        if navigation.pushes != pushes {
            stacks.show(pinned, parentProject: navigation.parentProject, root: boardRoot)
        }
        stacks.reselected(pinned, parentProject: navigation.parentProject)

        #expect(stacks.page == .init(selection: pinned))
        stacks.reselected(.project("p"), parentProject: nil)
        #expect(stacks.page == .init(selection: .project("p")))
    }
}

@Suite("Neo list")
struct NeoListTests {
    @Test func slotOnesPinIsTheListsSide() {
        var pins = NeoNavPins()
        #expect(pins.listMode(botMode: true) == .bots)
        pins.pin(.chats)
        #expect(pins.listMode(botMode: true) == .chats)
        pins.pin(.bots)
        #expect(pins.listMode(botMode: true) == .bots)
        // Without Bot Mode a Bots pin falls back to Chats.
        #expect(pins.listMode(botMode: false) == .chats)
    }

    @Test func typingSearchesAndSendAsks() {
        #expect(!NeoSearchOrAsk.searches(""))
        #expect(!NeoSearchOrAsk.searches("   "))
        #expect(NeoSearchOrAsk.searches(" nas "))
        #expect(NeoSearchOrAsk.message("  \n") == nil)
        #expect(NeoSearchOrAsk.message(" check the backups \n") == "check the backups")
    }

    @Test func composerFiltersTheCurrentPlacesText() {
        #expect(NeoSearchOrAsk.matches("  ", in: nil))
        #expect(NeoSearchOrAsk.matches(" cafe ", in: "Fix backups", "Check the Café"))
        #expect(!NeoSearchOrAsk.matches("cafe", in: "Fix backups", nil))
    }

    @Test func emptyComposerWaitsForDictationToListenBeforeSending() {
        #expect(!NeoSearchOrAsk.hasSendInput("  \n", dictationIsListening: false))
        #expect(NeoSearchOrAsk.hasSendInput("", dictationIsListening: true))
        #expect(NeoSearchOrAsk.hasSendInput("Check backups", dictationIsListening: false))
    }

    @Test func dictationKeepsTypedSearchTextAroundTheInsertion() {
        let text = "find 👋, please"
        let selected = text.range(of: "👋")!
        #expect(NeoSearchOrAsk.insertingDictation("  Hermes  ", in: text, replacing: selected) == "find Hermes, please")
        #expect(NeoSearchOrAsk.insertingDictation("  ", in: text, replacing: selected) == text)
        #expect(NeoSearchOrAsk.insertingDictation("today", in: text, replacing: text.endIndex..<text.endIndex) == "find 👋, please today")
    }

    @Test func onlyManagementPlacesOpenAutoArchivedChats() {
        #expect(NeoSearchOrAsk.Place.allCases.filter(\.opensManagementChat) == [.tasks, .needsYou])
    }

    @Test func headerFollowsTrackedScrollInBothDirectionsAndIgnoresJitter() {
        var header = NeoHeaderVisibility()
        header.scroll(to: 100)
        #expect(header.isVisible)
        header.begin(at: 0)
        header.scroll(to: 10)
        #expect(header.isVisible)
        header.scroll(to: 25)
        #expect(!header.isVisible)
        header.scroll(to: 20)
        #expect(!header.isVisible)
        header.scroll(to: 8)
        #expect(header.isVisible)
        header.end()
        header.scroll(to: 100)
        #expect(header.isVisible)
    }

    @Test func compactChromeDistinguishesScrollingFromChangesToTheViewport() {
        let initial = NeoScrollSample(offset: 150, topInset: 44, bottomInset: 110, viewportHeight: 800)
        let scrolled = NeoScrollSample(offset: 180, topInset: 44, bottomInset: 110, viewportHeight: 800)
        let tabsCollapsed = NeoScrollSample(offset: 130, topInset: 44, bottomInset: 60, viewportHeight: 800)
        let headerHidden = NeoScrollSample(offset: 130, topInset: 0, bottomInset: 60, viewportHeight: 800)
        let viewportResized = NeoScrollSample(offset: 130, topInset: 0, bottomInset: 60, viewportHeight: 750)
        #expect(scrolled.hasSameLayout(as: initial))
        #expect(!tabsCollapsed.hasSameLayout(as: scrolled))
        #expect(!headerHidden.hasSameLayout(as: tabsCollapsed))
        #expect(!viewportResized.hasSameLayout(as: headerHidden))

        var header = NeoHeaderVisibility()
        header.begin(at: initial.position)
        header.scroll(to: scrolled.position)
        #expect(!header.isVisible)
        header.rebase(at: headerHidden.position)
        header.scroll(to: headerHidden.position - 8)
        #expect(!header.isVisible)
        header.scroll(to: headerHidden.position - 20)
        #expect(header.isVisible)
        header.end()
        header.rebase(at: 100)
        header.scroll(to: 150)
        #expect(header.isVisible)
    }

    @Test func headerTogglesWithoutScrollingAndRevealsAtTheTop() {
        var header = NeoHeaderVisibility()
        header.toggle()
        #expect(!header.isVisible)
        header.toggle()
        #expect(header.isVisible)
        header.toggle()
        header.begin(at: 5)
        header.scroll(to: 0)
        #expect(header.isVisible)
    }

    @Test func pullingPastTheTopRevealsATapHiddenHeaderAndReboundKeepsItVisible() {
        var header = NeoHeaderVisibility()
        header.toggle()
        header.scroll(to: -24)
        #expect(!header.isVisible)
        header.begin(at: 0)
        header.scroll(to: -0.5)
        #expect(!header.isVisible)
        header.scroll(to: -24)
        #expect(header.isVisible)
        header.scroll(to: 0)
        #expect(header.isVisible)
    }

    @Test func compactComposerShortcutsAndTargetsFollowTheOpenScreen() {
        typealias Place = NeoSearchOrAsk.Place
        let shortcuts: [Place: NeoSearchOrAsk.Shortcut] = [
            .home: .chatCreation, .chats: .chatCreation, .board: .newCard,
            .projects: .newProject, .routines: .newAutomation
        ]
        for place in Place.allCases {
            #expect(place.composerShortcut == shortcuts[place])
            switch place {
            case .chats:
                #expect(place.composerTarget(hasDefaultBot: true) == .newChat)
                #expect(place.composerTarget(hasDefaultBot: false) == .newChat)
            case .tasks, .needsYou:
                #expect(place.composerTarget(hasDefaultBot: true) == .managementChat)
                #expect(place.composerTarget(hasDefaultBot: false) == nil)
            case .home, .library, .board, .projects, .skills, .routines:
                #expect(place.composerTarget(hasDefaultBot: true) == .botChat)
                #expect(place.composerTarget(hasDefaultBot: false) == .newChat)
            }
        }
    }

    @Test func anOpenProjectTargetsItsOwnNewChatWithOrWithoutADefaultBot() {
        for hasDefaultBot in [true, false] {
            let target = NeoSearchOrAsk.Place.projects.composerTarget(hasDefaultBot: hasDefaultBot, projectID: "neo")
            #expect(target == .projectChat("neo"))
            #expect(target?.supportsModelPicker == true)
        }
        #expect(NeoNavStacks.Page(selection: .project("neo")).showsGlobalComposer)
        #expect(!NeoNavStacks.Page(selection: nil, parentProject: "neo").showsGlobalComposer)
    }

    @Test func aMessageToTheDefaultBotSaysWhichScreenItCameFrom() {
        typealias Place = NeoSearchOrAsk.Place
        #expect(NeoSearchOrAsk.message(" add a card ", from: .board, detail: "Neo", to: .botChat) == "[Board · Neo] add a card")
        #expect(NeoSearchOrAsk.message("why?", from: .needsYou, to: .managementChat) == "[Needs You] why?")
        #expect(NeoSearchOrAsk.message("hi", from: .library, detail: "  ", to: .botChat) == "[Library] hi")
        #expect(NeoSearchOrAsk.message("hi", from: .home, to: .botChat) == "hi")
        #expect(NeoSearchOrAsk.message("hi", from: .chats, to: .newChat) == "hi")
        #expect(NeoSearchOrAsk.message("hi", from: .projects, detail: "neo", to: .projectChat("neo")) == "hi")
        #expect(NeoSearchOrAsk.message("hi", from: .board, to: .newChat) == "hi", "no default Bot: a new chat gets the words as typed")
        #expect(NeoSearchOrAsk.message("   ", from: .board, to: .botChat) == nil)
        for place in Place.allCases where place != .home && place != .chats {
            #expect(place.contextLabel != nil)
        }
    }

    @Test func onlyNewSessionsOfferTheModelPicker() {
        #expect(NeoSearchOrAsk.ComposerTarget.newChat.supportsModelPicker)
        #expect(NeoSearchOrAsk.ComposerTarget.managementChat.supportsModelPicker)
        #expect(!NeoSearchOrAsk.ComposerTarget.botChat.supportsModelPicker)
    }

    @Test func collapsedComposerOnlyKeepsItsBackdropWithIncreaseContrast() {
        #expect(!NeoNavPresentation.collapsed.showsComposerBackdrop(increaseContrast: false))
        #expect(NeoNavPresentation.collapsed.showsComposerBackdrop(increaseContrast: true))
        for presentation in [NeoNavPresentation.expanded, .hidden] {
            #expect(presentation.showsComposerBackdrop(increaseContrast: false))
            #expect(presentation.showsComposerBackdrop(increaseContrast: true))
        }
    }

    @Test func navigationPresentsFourSlotsOrOneActiveIconButNotBoth() {
        #expect(NeoNavPresentation(isCollapsed: false, keyboardIsUp: false) == .expanded)
        #expect(NeoNavPresentation(isCollapsed: true, keyboardIsUp: false) == .collapsed)
        #expect(NeoNavPresentation(isCollapsed: false, keyboardIsUp: true) == .hidden)
        #expect(NeoNavPresentation(isCollapsed: true, keyboardIsUp: true) == .hidden)
    }

    @Test func onePillAtATime() {
        #expect(NeoListPills.filters == [.unread, .needsYou, .running])
        #expect(NeoListPills.chatFilters == [.unread, .running])
        #expect(NeoListPills.toggled(.all, tapping: .unread) == .unread)
        #expect(NeoListPills.toggled(.unread, tapping: .running) == .running)
        #expect(NeoListPills.toggled(.running, tapping: .running) == .all)
    }

    @Test func compactChatsIgnoreTheRegularNeedsYouFilter() {
        let stored = InboxFilter.needsYou
        #expect(NeoListPills.effectiveChatFilter(stored, compact: false) == .needsYou)
        #expect(NeoListPills.effectiveChatFilter(stored, compact: true) == .all)
        #expect(NeoListPills.effectiveChatFilter(stored, compact: false) == .needsYou)
        #expect(NeoListPills.effectiveChatFilter(.all, compact: true) == .all)
        #expect(NeoListPills.effectiveChatFilter(.unread, compact: true) == .unread)
        #expect(NeoListPills.effectiveChatFilter(.running, compact: true) == .running)
    }

    @Test func defaultBotOverrideWinsWhileTheProfileExists() {
        let apollo = BotProfile(json: .object(["name": .string("default"), "display_name": .string("Apollo")]))
        let ops = BotProfile(json: .object(["name": .string("ops")]))
        let bots = [apollo, ops]
        #expect(NeoDefaultBot.selected(in: bots, override: nil) == apollo)
        #expect(NeoDefaultBot.selected(in: bots, override: "ops") == ops)
        #expect(NeoDefaultBot.selected(in: [apollo], override: "ops") == apollo)
        #expect(NeoDefaultBot.selected(in: [ops], override: nil) == nil)
        #expect(NeoDefaultBot.selected(in: [], override: "ops") == nil)
    }

    @Test func defaultBotOverridePersistsPerGateway() throws {
        let suite = "neo-default-bot-tests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let first = UUID()
        let second = UUID()
        #expect(NeoDefaultBot.load(for: first, from: defaults) == nil)
        NeoDefaultBot.save("ops", for: first, to: defaults)
        NeoDefaultBot.save("researcher", for: second, to: defaults)
        let reopened = try #require(UserDefaults(suiteName: suite))
        #expect(NeoDefaultBot.load(for: first, from: reopened) == "ops")
        #expect(NeoDefaultBot.load(for: second, from: reopened) == "researcher")
    }
}
