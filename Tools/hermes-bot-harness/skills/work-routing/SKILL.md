---
name: work-routing
description: Route persistent work from Bot Chat or a normal chat into one Kanban card on the pilot Board, with goal_mode when the work needs several turns.
---

# Work routing

Use this when a request might outlive the conversation, needs its own workspace, or will be run
by a worker profile. One piece of persistent work is one Kanban card on the pilot Board. The
native Kanban tools (`work_promote`, `work_continue`, `kanban_*`) are the only record.

Apply the rules in this order: authority and persistence first, isolation and parallelism
second, presentation last. The skill suggests a route; the tool handlers check authority, card
identity and the operation key, and the native dispatcher decides what actually runs.

## 1. Authority and persistence

1. Decide whether the work must persist: it must survive this session, needs a separate
   workspace, or another profile will run it. If yes, promote it to a card with `work_promote`.
2. Pass a stable `operation_key` for the request and the exact request that asked for the card
   as `trigger` (a short quote, secrets removed). Reconnect or a repeated request uses the same
   `operation_key`; the handler returns the existing card, including an archived one. Never
   create a second card for the same request by changing the key.
3. Card identity is `tasks.id` within the Board. Never look a card up by title or by
   `session_id`. `session_id` only points at where the work came from.
4. Continue an existing card from any authorised chat, including a normal chat after Bot Chat,
   with `work_continue(task_id=…)`. It returns the same `tasks.id`; it never creates a card or
   a new run. Inside a card, a worker uses the native `kanban_*` tools on its own card.
5. Stop is a brake. After a Stop (a reclaimed run) there is no automatic continuation: a
   replayed promotion returns the card untouched, `work_continue` refuses, and the goal loop
   stops instead of starting another turn. Do not work around a Stop by creating a new card
   with a fresh key.
6. Write the card body as the user's task, nothing else. No unrelated personal session
   content, no secrets, no transcript. The body always states its acceptance criteria, because
   the native goal judge compares the worker's reply with the card title and body.
7. Set `goal_mode: true` on persistent cards that need several turns, with `goal_max_turns`
   (the budget). A goal_mode card ends through `kanban_complete`, never through the judge's
   verdict alone. One turn of work does not need goal_mode.

### When the bot re-enters work

The native dispatcher picks up ready cards. Do not start a second dispatcher or a duplicate
child because a session reconnected or a cron fired. A blocked card that needs a person is
left for the Board; a card that needs classification, Recovery or budgets is PR 2b's job.

## 2. Isolation and parallelism

- Real prerequisite edges only: Native `parents` are the cards that must finish first; a card with
  `parents` stays in todo until every one of them is done. Promote the Todo cards first, then
  promote the Subgoal with `parents=[todo ids]`, then the Goal with `parents=[subgoal ids]`. Never
  link independent siblings to each other just to group them; the Board reads an edge as a real
  dependency.
- Give an upper card (Goal, Subgoal) its own acceptance criteria, including checking the child
  cards' evidence before it completes. Each child card states its owner (assignee), its scope and
  the evidence it must leave. When the upper card's worker runs, read the child cards' runs and
  evidence with the native Kanban tools, then complete the upper card with `kanban_complete`.
- A short, separable parallel review whose result the parent collects can stay in
  `delegate_task` (pilot: depth 1, at most two concurrent children). Use a card when the work
  must survive the session, needs a separate workspace or another profile runs it.

## 3. Presentation and hand-off

- Choose the route with the matrix below, in order: authority and persistence, then isolation
  and parallelism, then what the person sees.
- Tell the person the card id, the Board and what happens next. Use the same card id in the
  Board, Task list and any Vault or spec projection.

| Work condition | What the bot does |
| --- | --- |
| One conversation, one reversible step | Do it in the same turn. |
| Same session, several steps or acceptance criteria | Track the steps with `todo_list`; continue the turn with `/goal` and a text subgoal when needed. |
| Short, separable parallel review; the parent takes the result | `delegate_task` runs the child; the parent collects the evidence. Pilot: depth 1, at most two concurrent children. |
| Must survive the session, needs its own workspace, or another profile runs it | Promote a Kanban card with `work_promote`. The dispatcher gives it to a worker; use `goal_mode` when it needs several turns. |
| A calendar job starts the work, or the Board has work left from an earlier run | The native cron starts one occurrence and, when needed, a check turn. |
| A person's input stops part of the work | `clarify` for a short choice; the Board for a lasting Decision. Independent work continues. |

## Tool contracts

`work_promote` takes `title`, `body`, `acceptance_criteria`, `assignee`, `trigger`,
`operation_key`, optional `parents`, `goal_mode`, `goal_max_turns`, `workspace_kind`,
`workspace_path`, `branch_name`, `project`, `tenant`, `priority`, `skills`, `model`,
`provider`, `completion_contract` and `board`. It returns `{task_id, status, created,
duplicate, body_sha256, promotion_record, gaps}`. A refusal returns `{ok: false, code, error}`
and writes nothing. Refusals for permission scope, workspace, tenant, run or card identity
are final: report them, do not retry with another profile or board.

`work_continue` takes `task_id` and optional `note`, `trigger`, `operation_key`, `board`. It
records the continuation on the card's native event timeline and returns the same `task_id`.
It does not change the card's status or start a run.

At promotion the handler writes a `work_promoted` task event with the opaque session ref,
trigger, body hash, parent edges, worker profile, model/provider override, goal settings,
capability manifest ref and outcome pointers. Unknown values are written as `unknown` and
counted; a missing ref never blocks promotion. At completion a `work_promotion_outcome` event
records the native retry and completion outcome.
