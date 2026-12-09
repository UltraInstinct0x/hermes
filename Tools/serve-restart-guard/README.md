# serve-restart-guard

Moved from hermes-bot-app@c2862193 on 2026-12-09.

**Workaround.** After a hermes-agent update, it restarts any `hermes-serve` unit that is still running the old code.

## Why

`hermes update` restarts the serve units itself, but only while the updater process survives.

On 2026-11-26 the updater stopped right after its build stage, in the same second it restarted `hermes-serve-desktop`. Its receipt still says `outcome: running`. `hermes-serve` (port 9119) is the upstream of the BFF and the call hub, and it kept running the code from 2026-11-09. Every Bot Chat attach from the desktop and the iPhone failed with:

```
cannot import name 'SHELL_RC_FILES' from 'agent.file_safety'
```

It stayed broken until the unit was restarted by hand.

hermes-agent does not restart such a unit. It only records a reminder (`hermes_cli/update_serve_obligations.py`), and the new serve logs `unit restart still pending`.

It was not verified what launched that update, or why the updater process ended.

## What it does

1. `hermes-serve-restart-guard.path` watches `~/.hermes/hermes-agent/.git/logs/HEAD`, which changes on every update, checkout or reset. A change starts the service.
2. The service runs `hermes-serve-restart-guard.sh` in its own unit, so it survives the serve restarts it makes.
3. The script waits while the newest `~/.hermes/logs/update_receipts/update_*.json` says `outcome: running` and the `pid` it recorded is still alive (at most 30 minutes), then waits a short settle time. Process names are no signal here, because Hermes runs as `python3 -I -c …`. The receipt is written at the plan stage, before HEAD moves. A receipt left at `running` by a dead pid, as on 2026-11-26, means the updater is gone, so the guard goes on.
4. It compares each active `hermes-serve*` and `hermes-gateway*` unit's `ActiveEnterTimestamp` with the time HEAD moved:
   - `hermes-serve` and `hermes-serve-desktop`, if they started earlier, are restarted through `~/.local/bin/hermes-restart`. That script refuses while a delegation is running, so the guard retries every minute for up to 30 minutes.
   - Other stale units, including gateways, are only logged. A gateway restart ends live turns, and the updater restarts the gateways it paused.

The script does nothing when the updater finished its own restarts.

## Install on the box

```sh
mkdir -p ~/hermes-bot/serve-restart-guard
cp Tools/serve-restart-guard/hermes-serve-restart-guard.sh ~/hermes-bot/serve-restart-guard/
chmod +x ~/hermes-bot/serve-restart-guard/hermes-serve-restart-guard.sh
cp Tools/serve-restart-guard/hermes-serve-restart-guard.{path,service} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now hermes-serve-restart-guard.path
```

Check it without restarting anything:

```sh
GUARD_DRY_RUN=1 GUARD_SETTLE_S=0 ~/hermes-bot/serve-restart-guard/hermes-serve-restart-guard.sh
```

Logs:

```sh
journalctl --user -u hermes-serve-restart-guard
```

## Remove when

`hermes update` restarts a pending serve unit on its own. To check after an update: the new `hermes-serve-desktop` no longer logs `unit restart still pending`, and the guard's journal says `no stale serve unit`.

Remove it with:

```sh
systemctl --user disable --now hermes-serve-restart-guard.path
```

Then delete the two unit files and `~/hermes-bot/serve-restart-guard`.
