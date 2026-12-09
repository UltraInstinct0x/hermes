# Box

The box-side services behind Neo. They run on the always-on Linux box next to the Hermes gateway (`hermes serve`). They moved here from the private `hermes-bot-app` repo on 2026-12-09. The box's Hermes plugins are in `Tools/` (`hermes-bot-*`, `box-voice`, `mem0-goku`, `telegram-bridge` and the rest), next to upstream's `Tools/hermes-app-push`.

| Folder | What it is |
| --- | --- |
| `bff/` | The Backend-For-Frontend (`hermes-bot-bff.service`): pairing, device auth, the gateway proxy, presence, APNs and web push, the sealed push relay and the call route. Dependency-free Node. |
| `call/` | Server-held calls: the call hub (`hermes-bot-call-hub.service`) and the voice modules it imports. `call/README.md` lists the call plugins in `Tools/`. |
| `scripts/` | Box scripts: the BFF and harness deploy scripts and the Phase 0 push install check. |

## Test

```sh
node --test Box/bff/tests/*.test.mjs
(cd Box/call && node --test box/call-hub/tests/*.test.mjs)
(cd Box/scripts && python -m pytest -q)
(cd Tools/<plugin> && python -m pytest -q)     # each plugin with a pytest.ini or tests/
```

The plugin tests need only `pytest`: each plugin's tests carry their own Hermes fakes. `mem0-goku` needs a Hermes Agent checkout on `PYTHONPATH` and `httpx`.

## Deploy

Nothing in this folder deploys itself, and no script restarts the gateway. Values that identify the box, the Mac or an account stay on the box. Each folder documents its env keys with placeholders.

| What | How |
| --- | --- |
| BFF | On the box, from a clean checkout of `origin/neo`: `bash Box/scripts/deploy-bff.sh --plan`, then `--deploy-idle` once no call or delegation is live. |
| Call hub | From the Mac: `DEPLOY_HOST=<box-ssh-host> Box/call/scripts/deploy-call-hub.sh`, then run the printed restart commands. |
| A plugin | Copy `Tools/<plugin>/` to `~/.hermes/profiles/<profile>/plugins/<plugin>/` (or `~/.hermes/plugins/` for the default profile), back up the old copy first, then start a new session. Each plugin README has its own steps. |
| Harness | `Box/scripts/deploy-harness-pilot.sh` (see `Tools/hermes-bot-harness/README.md`). |

Secrets live in 0600 files on the box (for example `~/.secrets/*.env`). Only key names appear here.
