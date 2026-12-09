# Box/scripts

Moved from hermes-bot-app@c2862193 on 2026-12-09 (`box/scripts/`, plus `scripts/deploy-bff.sh` and `scripts/deploy-harness-pilot.sh` from that repo's root).

| File | What it does |
| --- | --- |
| `oracle_phase0.py` | Stages the S35 profile alignment on the box without restarting any service. It reads `Tools/hermes-bot-push`. Test: `cd Box/scripts && python -m pytest -q`. |
| `deploy-bff.sh` | Deploys `Box/bff` to `~/hermes-bot/bff` on the box. Run it on the box from a clean checkout of the reviewed `origin/neo` commit: `--plan` first, then `--deploy-idle`. It restarts only `hermes-bot-bff.service`. |
| `deploy-harness-pilot.sh` | Stages `Tools/hermes-bot-harness` into the `hermesbot` profile of the shared gateway home, with a backup and a `--verify` step (see `Tools/hermes-bot-harness/README.md`). |

The call hub's deploy script lives with the hub: `Box/call/scripts/deploy-call-hub.sh`.
