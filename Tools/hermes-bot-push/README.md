# hermes-bot-push (box plugin)

Moved from hermes-bot-app@c2862193 on 2026-12-09.

Tells the Hermes Bot BFF when a bot waits on a human, so the BFF can push the owner's iPhone (Live Activity or
alert, see `specs/S22-push-and-always-on.md`). **Observer only**: it never answers, approves or blocks.

- On official Hermes, `on_session_prompt` and `on_session_prompt_settled` supply the gateway's native prompt id
  and redacted metadata. The ordered sender reads `approvals-ledger.sqlite3` **read-only** for that exact prompt
  when available; a missing or unreadable ledger does not block delivery. Frame-based clarify uses an `srq-` id,
  while approval controls keep their native approval id. The opaque ledger row id is never sent.
- Older gateways without the session prompt hooks still use `on_human_input_request` and
  `on_human_input_resolved` and the legacy `state.db` ledger where available. A missing table does not prevent
  fallback to the human-input hook id. Hidden kinds still use the human-input hooks.
- It posts `request.opened` and `request.resolved` to the BFF intake over loopback with a shared secret
  (`x-hermes-push-secret`). It refuses any URL that is not `http://127.0.0.1`/`localhost`/`[::1]`.
- `sudo`, `secret` and other hidden kinds send NO prompt text. Messaging-platform prompts are skipped.
- Every failure (no secret yet, BFF down, APNs disabled so the intake is 404) is one journal line
  (`hermes-bot-push: ...`), never an exception, never the secret.

## What runs right now (S25, `specs/S25-live-activity-session-summary.md`)

For the running-session summary of the always-on Hermes bubble it also observes `pre_llm_call` (a turn starts),
`pre_tool_call` and `post_tool_call` (the current tool NAME only, never its arguments), `on_session_end` (the turn
ends) and `subagent_start` / `subagent_stop` (delegated children, one group per delegating turn; a single task
carries its goal, several only their counts). The hooks return nothing; each one only updates an in-memory board
under a lock and wakes ONE daemon sender, because `pre_tool_call` runs on every tool call and fails closed on a
timeout. The sender posts this process's whole snapshot (`running.state`, source `<profile>:<pid>`) at most every
5 s (a burst of tool calls waits 1 s and becomes one post), again every 60 s while something runs (the BFF drops a
process that stops reporting after 3 minutes), and once more, empty, when everything ended. A BFF that does not
take it (push off, BFF down) costs one journal line per outage, not one per post. No user message, tool argument or
reply text is ever sent. `HERMES_BOT_PUSH_RUNNING=0` switches this part off.

## Configuration (all optional)

| Env | Default | Meaning |
| --- | --- | --- |
| `HERMES_BOT_PUSH_URL` | `http://127.0.0.1:8791/bff/internal/push-event` | the BFF intake (loopback only) |
| `HERMES_BOT_PUSH_RUNNING` | `1` | `0` turns off the running-session summary hooks (S25) |
| `HERMES_BOT_PUSH_SECRET_FILE` | `<hermes root>/runtime/bff/push-intake-secret` | the secret the BFF creates (0600) when APNs is configured |

`<hermes root>` is `~/.hermes` for a profile at `~/.hermes/profiles/<name>`.

## Install on the box

Copy this folder to `~/.hermes/profiles/hermesbot/plugins/hermes-bot-push/` and restart that profile's gateway
after its open requests have settled. The plugin is inert
until the BFF has APNs configured (the intake answers 404 and the plugin logs one line per request).
It does not replace `human-input-notify`; both can run.

## Tests

`python -m pytest -q` in this folder (no Hermes needed; a throwaway sqlite file and a local http.server stand in).
