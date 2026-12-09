# Hermes Bot Ledger

Moved from hermes-bot-app@c2862193 on 2026-12-09.

This optional Hermes plugin observes approvals and clarifications published by the official gateway's
session owner. It requires `on_session_prompt`, `on_session_prompt_settled` and the `plugin-rpc-v1`
gateway capability (verified against NousResearch main at `46c471122f4ac777f592c6cdeb84dcaabf68ad0`).
Install and enable the plugin in each profile that should contribute to the inbox, following the
same profile-local plugin setup as the Telegram bridge.

Each profile writes its own `approvals-ledger.sqlite3` in its Hermes home. Rows carry a persisted,
opaque random `ledger_id` and a separate native `request_id`. Only bounded, already-redacted display
details are kept; the plugin does not store answers or observe credential prompts. A settle event
records that a prompt stopped being open, not who won or what they chose. After a gateway or plugin
restart, a row with no recorded settlement appears as `unverified` in recent/history, never in
`open`. Prompts the gateway never publishes to a viewer are not observed.

The gateway authorizes and routes `plugin.hermes-bot-ledger.list` and
`plugin.hermes-bot-ledger.history` to the owning profile. They take a gateway-routed `profile`;
history additionally accepts `limit`, `before`, and `before_id`. There is no answer RPC. Existing
attached-session controls remain the authority for responding to a prompt.

Run the plugin tests with `python -m pytest -q` from this directory.
