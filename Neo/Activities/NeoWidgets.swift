import SwiftUI
import WidgetKit

@main
struct NeoWidgets: WidgetBundle {
    var body: some Widget {
        TurnActivityWidget()
        TalkActivityWidget()
        TalkControl()
        NeoRequestLiveActivity()
    }
}
