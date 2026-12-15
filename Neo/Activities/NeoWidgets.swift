import SwiftUI
import WidgetKit

@main
struct NeoWidgets: WidgetBundle {
    var body: some Widget {
        TurnActivityWidget()
        TalkActivityWidget()
        TalkControl()
        // Upstream's Bot widget (HermesWidgets, docs/bots-groups-skills.md §1.1a).
        BotHomeWidget()
        NeoRequestLiveActivity()
    }
}
