# hermes-bot-vault-secret (box plugin)

Moved from the box on 2026-12-09: it was never in a repo. Source copy: `~/.hermes/profiles/hermesbot/plugins/hermes-bot-vault-secret` (version 0.1.0, the same files as the `appdev` copy, `*.bak*` files left out).

Adds `vault_save_secret`. It asks the person for an API key or token in the surface's masked `vault.save_login` box and stores it as a Bitwarden item (secure note). The value never enters the conversation, logs or argv. It needs an unlocked Bitwarden vault on the box.

Install: copy this folder to `~/.hermes/profiles/<profile>/plugins/hermes-bot-vault-secret/` and start a new session. There are no tests.
