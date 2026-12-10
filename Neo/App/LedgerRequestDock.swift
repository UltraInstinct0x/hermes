import HermesKit
import SwiftUI

struct LedgerRequestDock: View {
    let conversation: ConversationModel
    let app: AppModel
    let askerName: String

    var body: some View {
        if let card = conversation.ledgerApproval {
            ApprovalCard(approval: card.prompt.approval, asker: askerName) { choice in
                Task {
                    let outcome = await app.needsYou.answerNativeRequest(card.reference, selection: .approval(allow: choice == .once),
                                                                         shown: card.prompt.command ?? "", choiceOnCard: choice)
                    guard conversation.ledgerApproval?.reference == card.reference else { return }
                    if let outcome {
                        conversation.finishLedgerRequest(card.reference, outcome: outcome)
                    } else {
                        conversation.banner = .invalidResponse(String(localized: "Couldn't answer. Check again."))
                    }
                }
            }
            .id(card.reference)
        } else if let card = conversation.ledgerClarification {
            let request = HermesRequest(id: card.reference.requestId, method: "clarify", kind: .clarify([card.question]))
            ClarifyCard(request: request, questions: [card.question], conversation: conversation) { answer in
                Task {
                    let outcome = await app.needsYou.answerNativeRequest(card.reference, selection: .clarification(answer),
                                                                        shown: card.question.question, acceptsTypedAnswer: true)
                    guard conversation.ledgerClarification?.reference == card.reference else { return }
                    if let outcome {
                        conversation.finishLedgerRequest(card.reference, outcome: outcome)
                    } else {
                        conversation.banner = .invalidResponse(String(localized: "Couldn't answer. Check again."))
                    }
                }
            }
            .id(card.reference)
        }
    }
}

/// The phone change this Bot asked for, docked above the composer while it waits, over any request (docs/neo-phone.md §2).
struct LedgerPhoneChangeDock: View {
    let conversation: ConversationModel
    let askerName: String

    var body: some View {
        #if os(iOS)
        if let change = conversation.waitingPhoneChange {
            NeoPhoneChangeCard(change: change, asker: askerName)
                .id(change.id)
                .transition(.blurReplace)
        }
        #endif
    }
}
