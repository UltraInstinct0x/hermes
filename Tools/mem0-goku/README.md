# mem0-goku (Hermes memory provider plugin)

Moved from hermes-bot-app@c2862193 on 2026-12-09.

Box-only plugin, now under version control. Deployed copies (identical):
`~/.hermes/plugins/mem0-goku/` (default profile) and
`~/.hermes/profiles/hermesbot/plugins/mem0-goku/` (hermesbot has its own copy).
Config (host, api_key, user_id, agent_id, optional half_life_days) comes from each profile's `mem0.json`.

Behaviour:
- Reads (`mem0_search`, `mem0_profile`, automatic prefetch) are user-wide across all agents. Pass `agent_id` to scope.
- Writes are always tagged with this agent's own `agent_id`.
- Results rank by `score * exp(-age_days / half_life_days)` (default 90, 0 disables), plus a small own-agent boost. Nothing is hidden.
- Every recalled memory is labelled `[agent, age]`. Automatic prefetch is bounded to 5 items / about 1200 characters.

`mem0_gardener.py` is a read-only report of duplicate and stale candidates for owner review. It never deletes and is not scheduled.

Tests: `PYTHONPATH=<hermes-agent> python3 -m pytest Tools/mem0-goku`
