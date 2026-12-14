# Hermes Bot Suggestions

Neo's Routines → Suggested uses this optional Hermes Agent plugin, not the interactive
`/suggestions` command. It requires a Hermes Agent version with `cron.suggestion_catalog`
and `cron.suggestions`. It reuses the gateway profile's existing suggestions and cron store.

On the Box, copy this directory into the gateway profile's `plugins/` directory, add
`hermes-bot-suggestions` to that profile's `plugins.enabled` in `config.yaml`, and restart
Hermes Serve when approved. No BFF changes are needed. Open Neo in Bot Mode and refresh Routines.
Without a compatible plugin, the rest of Routines works as before.

The authenticated gateway's `command.dispatch` calls `neo-suggestions` with:

- `list` or `list {"seed": false}` — list pending suggestions; seed the catalog by default.
- `accept {"id": "<id>"}` — create the job from the stored suggestion.
- `dismiss {"id": "<id>"}` — retire the stored suggestion without creating a job.

Each command returns a single JSON object in the RPC's `output`. On session-authority gateways,
the RPC uses the gateway profile's Bot Chat for authorization.
