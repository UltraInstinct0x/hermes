#if os(iOS)
import HermesKit
import SwiftUI
import UIKit

/// One window's slot stacks (`NeoNavStacks`), shared by the stacks and the nav under them.
@Observable
final class NeoNavStacksModel {
    var stacks = NeoNavStacks()
    /// Each slot's root as the nav last opened it. A Board pin's board is fixed here until the nav
    /// opens the slot again, so the board a link opens over it never replaces it underneath.
    private var roots: [NeoNavSlot: SidebarItem?] = [:]
    /// Each slot's navigation controller, which a tap on the lit slot pops to its root.
    @ObservationIgnored private var controllers: [NeoNavSlot: WeakController] = [:]

    var isLibraryRoot: Bool { roots[.three] == .some(.library) }

    func root(_ slot: NeoNavSlot, in workspace: BotWorkspace) -> SidebarItem? {
        if let root = roots[slot] { return root }
        let root = Self.resolveRoot(slot, in: workspace)
        roots[slot] = root
        return root
    }

    /// The slot's root from its pin now, as the nav opens it.
    @discardableResult
    func reopenRoot(_ slot: NeoNavSlot, in workspace: BotWorkspace) -> SidebarItem? {
        let root = Self.resolveRoot(slot, in: workspace)
        if roots[slot] != root { roots[slot] = root }
        return root
    }

    /// Slot 3 shows Library at its root, whatever is pinned there, until the nav opens the slot
    /// again: the chat list's search handing its results over (`docs/neo-library.md` §3).
    func showLibrary() {
        roots[.three] = .library
    }

    func switchBoardRoot(to selection: SidebarItem) {
        roots[.three] = selection
    }

    /// Bot Mode came or went: the pins' places change with it.
    func forgetRoots() {
        roots = [:]
    }

    private static func resolveRoot(_ slot: NeoNavSlot, in workspace: BotWorkspace) -> SidebarItem? {
        let destination = NeoNavPinsModel.shared.pins.destination(for: slot, botMode: workspace.roster != nil)
        let last = NeoNavBoard.lastUsed(for: workspace.id)
        let board = NeoNavBoard.project(lastUsed: last, listed: { workspace.projects?.project($0) != nil })
        return NeoNavStacks.rootSelection(for: destination, lastBoard: board)
    }

    func register(_ controller: UINavigationController?, for slot: NeoNavSlot) {
        controllers[slot] = WeakController(controller: controller)
    }

    /// Pops the slot's stack to its root in UIKit, as the back button's menu would: SwiftUI follows
    /// it, closing every page on the way, the selection's and the screens' own. Returns whether
    /// there was a stack to pop.
    func popToRoot(_ slot: NeoNavSlot, animated: Bool) -> Bool {
        guard let controller = controllers[slot]?.controller else { return false }
        if controller.viewControllers.count > 1 { controller.popToRootViewController(animated: animated) }
        return true
    }

    struct WeakController {
        weak var controller: UINavigationController?
    }
}

/// iPhone's slots, each with its own navigation stack, in place of the collapsed split view's one
/// stack (`docs/neo-interface.md`, Bottom navigation). Slot 1's root is the chat list; the others'
/// are their pinned places. The screen the selection asks for is pushed in the slot that owns it.
/// Back and the edge swipe pop pages inside a place only: at a place's root there is nothing to go
/// back to, so a swipe there does nothing.
struct NeoNavStacksView: View {
    @Bindable var workspace: BotWorkspace
    let model: NeoNavStacksModel
    let chrome: NeoNavChrome
    let clearChatsDraft: () -> Void

    @State private var windowWidth: CGFloat = 0

    private var stacks: NeoNavStacks { model.stacks }
    private var botMode: Bool { workspace.roster != nil }
    private var slotOneIsHome: Bool {
        NeoNavPinsModel.shared.pins.destination(for: .one, botMode: botMode) == .bots
    }

    var body: some View {
        // A tab view with its bar hidden: each slot's stack, its pages and its scroll stay as they
        // were while another slot is in front, and a slot's screens appear and disappear with it.
        TabView(selection: Binding(get: { stacks.current }, set: { _ in })) {
            ForEach(NeoNavSlot.allCases, id: \.self) { slot in
                stack(for: slot)
                    .tag(slot)
                    .toolbarVisibility(.hidden, for: .tabBar)
            }
        }
        .environment(\.sidebarIsCompact, true)
        .environment(\.libraryNavigation, LibraryNavigation(
            expectChatOverLibrary: { [model] in model.stacks.expectChat(over: .three) },
            showLibrary: {
                clearChatsDraft()
                model.showLibrary()
            }))
        .environment(\.windowWidth, windowWidth)
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { windowWidth = $0 }
        // Something was picked (a row, a link, a notification, New Chat, the nav): it shows in the
        // slot that owns it.
        .onChange(of: workspace.navigation.pushes) { show() }
        .onChange(of: workspace.selection) {
            var next = stacks
            next.reselected(workspace.selection, parentProject: workspace.navigation.parentProject)
            if next != stacks { model.stacks = next }
        }
        // What was on show went away under the person: back to the slot's root, or the list.
        .onChange(of: workspace.navigation.pops) {
            if stacks.current == .one {
                model.stacks.showList()
            } else {
                model.stacks.popped()
                reselectRoot(of: stacks.current)
            }
        }
        .onChange(of: workspace.chatListRequests) { model.stacks.showList() }
        .onChange(of: stacks.showsDetail, initial: true) { _, shows in workspace.setShowsDetail(shows) }
        // The list shows slot 1's pinned side whenever it is in front with nothing over it: a chat
        // opened in Bots (a Bot's search result, a run's Bot Chat) leaves it on the pin's side.
        .onChange(of: listSide, initial: true) { _, side in
            guard let side else { return }
            workspace.sidebarMode = side
        }
        .onChange(of: botMode) {
            model.forgetRoots()
            if stacks.current != .one, stacks.page == nil { workspace.pick(model.root(stacks.current, in: workspace)) }
        }
        .onAppear {
            // Back from a wide window (a Max turned upright): what it showed comes in front.
            if workspace.navigation.pushes > 0, workspace.navigation.showsDetail { show() }
        }
    }

    /// The side the list must switch to, while it is in front and on the other one.
    private var listSide: SidebarMode? {
        guard stacks.current == .one, stacks.page == nil else { return nil }
        let side = NeoNavPinsModel.shared.pins.listMode(botMode: botMode)
        return workspace.sidebarMode == side ? nil : side
    }

    private func show() {
        let fromAnotherSlot = stacks.slot(for: workspace.selection, parentProject: workspace.navigation.parentProject) != stacks.current
        var next = stacks
        next.show(workspace.selection, parentProject: workspace.navigation.parentProject,
                  slotOneIsHome: slotOneIsHome && workspace.sidebarMode == .bots) { model.root($0, in: workspace) }
        guard next != stacks else { return }
        // Arriving from another slot, the screen is there at once, without the list sliding away
        // under it.
        var transaction = Transaction(animation: fromAnotherSlot ? nil : .default)
        transaction.disablesAnimations = fromAnotherSlot
        withTransaction(transaction) { model.stacks = next }
    }

    // MARK: Stacks

    private func stack(for slot: NeoNavSlot) -> some View {
        let isFront = stacks.current == slot
        let rootChrome = isFront && stacks.page == nil ? chrome : nil
        let pageChrome = isFront && stacks.page?.showsGlobalComposer == true ? chrome : nil
        return NavigationStack {
            root(for: slot)
                .background(NeoStackProbe { model.register($0, for: slot) }.accessibilityHidden(true))
                .navigationDestination(isPresented: pageShown(in: slot)) {
                    DetailView(workspace: workspace)
                        .environment(\.neoNavChrome, pageChrome)
                        .environment(\.neoListScroll, pageChrome.map { NeoListScroll(setCollapsed: $0.setCollapsed) })
                        .toolbarVisibility(.hidden, for: .tabBar)
                }
        }
        .environment(\.neoNavChrome, rootChrome)
        .environment(\.neoListScroll, rootChrome.map { NeoListScroll(setCollapsed: $0.setCollapsed) })
    }

    @ViewBuilder
    private func root(for slot: NeoNavSlot) -> some View {
        if slot == .one {
            // Dragging the chat list, or the search results that take its place, puts the keyboard away.
            if slotOneIsHome, let roster = workspace.roster {
                NeoHome(workspace: workspace, roster: roster)
            } else {
                SidebarView(workspace: workspace)
                    .scrollDismissesKeyboard(.immediately)
            }
        } else {
            NeoPlaceRoot(workspace: workspace, selection: model.root(slot, in: workspace)) { selection in
                model.switchBoardRoot(to: selection)
                workspace.pick(selection)
            }
                .sheet(item: fileShown(at: slot)) { file in
                    GatewayFileSheet(file: file)
                        .environment(\.references, ReferenceContext(workspace: workspace))
                }
        }
    }

    /// The selection's page over the slot's root. Going back from it leaves the slot at its root,
    /// which for every slot but the list is selected again, once the stack has settled.
    private func pageShown(in slot: NeoNavSlot) -> Binding<Bool> {
        Binding {
            stacks.current == slot && stacks.page != nil
        } set: { shown in
            guard !shown, stacks.current == slot, stacks.page != nil else { return }
            model.stacks.popped()
            guard slot != .one else { return }
            reselectRoot(of: slot)
        }
    }

    /// Selects the slot's root again once this update is over, unless something else moved the
    /// nav meanwhile: a link that asks for the list (`chatListRequests`) comes in the same update
    /// as the screen it closes, and wins.
    private func reselectRoot(of slot: NeoNavSlot) {
        Task { @MainActor in
            guard model.stacks.current == slot, model.stacks.page == nil else { return }
            workspace.pick(model.root(slot, in: workspace))
        }
    }

    /// A gateway file a root opened (a Board's card): the page over a root has its own sheet.
    private func fileShown(at slot: NeoNavSlot) -> Binding<GatewayFile?> {
        Binding {
            stacks.current == slot && stacks.page == nil ? workspace.openedFile : nil
        } set: { file in
            if file == nil { workspace.openedFile = nil }
        }
    }
}

/// A slot's root: its pinned place, standing on its own.
private struct NeoPlaceRoot: View {
    let workspace: BotWorkspace
    let selection: SidebarItem?
    let switchBoard: (SidebarItem) -> Void

    @State private var draft = ""

    @ViewBuilder
    var body: some View {
        switch selection {
        case .feed?:
            TaskFeedScreen(workspace: workspace)
        case .tasks?:
            // Every Bot's routines with Bot chips (`docs/neo-tasks.md` §10); the gateway's own
            // tasks without Bot Mode.
            if workspace.roster != nil {
                RoutineBoardScreen(workspace: workspace)
            } else {
                TasksView(workspace: workspace)
                    .neoComposer(workspace: workspace, place: .ask, query: $draft)
            }
        case .allProjects?:
            AllProjectsView(workspace: workspace)
                .neoComposer(workspace: workspace, place: .ask, query: $draft)
        case .skills?:
            SkillsView(workspace: workspace)
        case .board(let id)?:
            BoardScreen(workspace: workspace, projectID: id, switchBoard: switchBoard)
                .id(id)
        case .needsYou?:
            NeedsYouHub(workspace: workspace)
        case .library?:
            LibraryScreen(workspace: workspace)
        default:
            EmptyView()
        }
    }
}

/// Hands the stack's navigation controller over once the root is in it.
private struct NeoStackProbe: UIViewRepresentable {
    let found: (UINavigationController?) -> Void

    func makeUIView(context: Context) -> ProbeView {
        let view = ProbeView()
        view.isUserInteractionEnabled = false
        view.found = found
        return view
    }

    func updateUIView(_ uiView: ProbeView, context: Context) {}

    final class ProbeView: UIView {
        var found: ((UINavigationController?) -> Void)?

        override func didMoveToWindow() {
            super.didMoveToWindow()
            guard window != nil else { return }
            // After this pass: the view controllers are in place, and a state change made while
            // SwiftUI updates is dropped.
            Task { @MainActor [weak self] in
                guard let self else { return }
                var responder: UIResponder? = self
                while let next = responder, !(next is UIViewController) { responder = next.next }
                let controller = (responder as? UIViewController)?.navigationController
                // The system tab bar stays hidden on every page; the nav is the slots' bar.
                controller?.tabBarController?.setTabBarHidden(true, animated: false)
                self.found?(controller)
            }
        }
    }
}
#endif
