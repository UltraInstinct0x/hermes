import Foundation
import Testing
@testable import HermesKit

@Suite("Neo nav stacks")
struct NeoNavStacksTests {
    /// The default pins' roots: Tasks, Projects, Needs You.
    private func root(_ slot: NeoNavSlot) -> SidebarItem? {
        switch slot {
        case .one: nil
        case .two: .feed
        case .three: .allProjects
        case .four: .needsYou
        }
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
}

@Suite("Neo list")
struct NeoListTests {
    @Test func slotOnesPinIsTheListsSide() {
        var pins = NeoNavPins()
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

    @Test func onePillAtATime() {
        #expect(NeoListPills.filters == [.unread, .needsYou, .running])
        #expect(NeoListPills.toggled(.all, tapping: .unread) == .unread)
        #expect(NeoListPills.toggled(.unread, tapping: .running) == .running)
        #expect(NeoListPills.toggled(.running, tapping: .running) == .all)
    }
}
