import Foundation

/// What a run's detail adds from its stored chat (`docs/neo-tasks.md` §4): its to-dos, the skills
/// it made and its last reply. Each card in the detail shows only when its part is here.
public struct TaskFeedDetail: Hashable, Sendable {
    /// The run's checklist as it last stood (`todo_list`), folded as the chat folds it.
    public var todos: [PlanItem]
    /// Skills the run wrote with `skill_manage`, each once.
    public var createdSkills: [String]
    /// What the run said last, in full.
    public var reply: String?

    public init(todos: [PlanItem] = [], createdSkills: [String] = [], reply: String? = nil) {
        self.todos = todos
        self.createdSkills = createdSkills
        self.reply = reply
    }

    public init(transcript: SessionTranscript) {
        let turns = TranscriptBuilder.build(transcript.messages).compactMap { item -> AssistantTurn? in
            if case .assistant(let turn) = item { return turn }
            return nil
        }
        var seen = Set<String>()
        self.init(
            todos: turns.last { !$0.plan.isEmpty }?.plan ?? [],
            createdSkills: turns.flatMap(\.createdSkills).filter { seen.insert($0).inserted },
            reply: ScheduledRuns.reply(in: transcript)
        )
    }

    public var todosDone: Int { todos.filter { $0.status == .completed }.count }
}
