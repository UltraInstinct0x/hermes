#if os(iOS)
import HermesBox
#endif
import HermesKit
import SwiftUI

/// Neo's additions to a turn's steps (`AssistantTurnView`), behind three small seams: which calls keep a step of
/// their own, what shows under a call's step, and what a folded turn keeps in view. Today only the phone plugin's
/// calls (`neo_calendar`, `neo_phone`, iPhone only): a change one asked for shows its state there for good, as an
/// answered request leaves its receipt (`docs/neo-phone.md` §2).
enum NeoToolSteps {
    /// Never folded into a run of like calls: the step carries the change's state.
    static func standsAlone(_ tool: ToolActivity) -> Bool {
        #if os(iOS)
        PhoneChangeMention.tools.contains(tool.name)
        #else
        false
        #endif
    }

    #if os(iOS)
    /// The calls of a turn whose change stays in view while the turn's steps are folded.
    static func keptFolded(_ turn: AssistantTurn) -> [ToolActivity] {
        turn.steps.compactMap { step in
            guard case .tool(let tool) = step,
                  PhoneChangeMention.mention(tool: tool.name, result: tool.result) != nil else { return nil }
            return tool
        }
    }
    #endif
}

/// Under a call's step: a phone change's state, or nothing.
struct NeoToolStepFooter: View {
    let tool: ToolActivity

    var body: some View {
        #if os(iOS)
        if let mention = PhoneChangeMention.mention(tool: tool.name, result: tool.result) {
            NeoPhoneChangeStep(mention: mention)
        }
        #endif
    }
}

/// A folded turn's phone changes, each with its state, where its steps would be.
struct NeoFoldedToolSteps: View {
    let turn: AssistantTurn

    var body: some View {
        #if os(iOS)
        let tools = NeoToolSteps.keptFolded(turn)
        if !tools.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                ForEach(tools) { tool in
                    NeoToolStepFooter(tool: tool)
                }
            }
        }
        #endif
    }
}
