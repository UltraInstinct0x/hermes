# hermes-bot-fleet (box plugin)

Moved from the box on 2026-12-09: it was never in a repo. Source copy: `~/.hermes/profiles/hermesbot/plugins/hermes-bot-fleet` (version 0.2.1, the same files as the `appdev` copy, `*.bak*` files left out).

Bot management for Hermes Bot: `bot_create` (clone `hermesbot` with its own identity, any catalog provider and model, clash check, limits, vault folder, Board card and a verified result in one call), `bot_list` and `bot_configure`. Messaging channels are never cloned. The logic lives in `provisioning.py`, in the plugin rather than in the hermes-agent fork.

Copies on the box when moved:

| Profile | State |
| --- | --- |
| `hermesbot`, `appdev` | Identical to this folder. |
| `scout` | Older. `provisioning.py` lacks the step that clears the inherited `gateway.standalone: true`, so the host ticker skips a new bot and its routines never fire. |

Install: copy this folder to `~/.hermes/profiles/<profile>/plugins/hermes-bot-fleet/` and start a new session. There are no tests.
