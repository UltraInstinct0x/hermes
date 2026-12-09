# human-input-notify (Mac plugin)

Moved from the Mac on 2026-12-09: it was never in a repo. Source copy: `~/.hermes/profiles/poke-mac/plugins/human-input-notify` (version 0.1.0, the only copy).

This plugin pushes every prompt that blocks on the owner (approvals, `clarify` questions, sudo) to Telegram and a macOS banner. It reminds after 20 s, 90 s and 180 s while the prompt is unanswered, and it says so when one expired. It only observes: it never answers, approves or blocks anything.

On a Mac, the Telegram message goes through the box's `notify-owner` relay over ssh. `HUMAN_INPUT_NOTIFY_SSH` names the box: an ssh alias or `user@host`. The default is the alias `oracle`. The live copy had the box's tailnet address built in, and this copy does not (see `env.example`).

Install: copy this folder to `~/.hermes/profiles/<profile>/plugins/human-input-notify/` and start a new session. There are no tests.
