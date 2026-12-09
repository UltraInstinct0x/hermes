# hermes-bot-grok-live

Moved from hermes-bot-app@c2862193 on 2026-12-09.

Grok Live (xAI's realtime voice) for Hermes Neo's Talk, billed to this box's SuperGrok sign-in.

The app can't hold the xAI credential, so this dashboard plugin relays its realtime socket: it opens
`wss://api.x.ai/v1/realtime` with the box's credential and passes frames both ways without reading or changing
them. The credential order is Hermes' own for xAI: the SuperGrok sign-in (`hermes auth add xai-oauth`), then
`XAI_API_KEY`. A sign-in that fails to refresh is a refusal, never a quiet switch to the billed key: while
`auth.json` holds an xAI sign-in (even one Hermes quarantined after a failed refresh), the key is never used.
Sign in again, or remove the sign-in (`hermes logout --provider xai-oauth`) to use the key. Neither
credential is sent to the app or logged. The app owns the conversation: its `session.update` (instructions,
voice, tools) and its audio.

Ported from [Hermes Conduit](https://github.com/kaishi00/hermes-conduit)'s
`notifier/dashboard/api/grok_live.py` (MIT, `LICENSE.conduit`). Changes: one profile (the one `hermes serve`
started with), no `?profile=`, no Conduit proxy, the limiter inlined, lower open-call caps for one owner.

## Routes

Mounted by `hermes serve` under `/api/plugins/hermes-bot-grok-live/`, behind the dashboard's auth. Through the
BFF, `status` is an ordinary `/api/*` request and `socket` is bridged by name (`Box/bff/server.mjs`,
`GROK_LIVE_SOCKET_PATH`, the box gateway only).

| Method | Path | Returns |
|---|---|---|
| GET | `status` | `{ok, available, reason, auth, model, voice, transport}`; `auth` is `subscription` or `api_key` |
| WebSocket | `socket` | xAI realtime events, relayed |

The socket takes the dashboard's own WebSocket credential (`?token=`, which the BFF injects, or a dashboard
`?ticket=`) and checks it with the same pair the core sockets and the bundled kanban plugin run
(`hermes_cli.web_server_chat._ws_auth_ok` and `_ws_request_is_allowed`). Those are private names: Hermes'
plugin lint warns about them, and a Hermes that moves them makes this socket refuse every call (4401) rather
than open unchecked.

| Close | Meaning |
|---|---|
| 4401 | Dashboard auth failed (past 30 refusals a minute, refused upgrades get a bare HTTP 403 instead) |
| 4503 | No xAI credential on the box, or its SuperGrok sign-in couldn't be read |
| 4400 | xAI refused the credential or the call, or closed it with one of its own 3000-4999 codes (named in the reason) |
| 4429 | Too many connections (10 starts a minute, 3 open at once), or xAI rate limiting |
| 4502 | xAI unreachable, the connection to xAI dropped, or the box timed out reading its sign-in (retryable) |
| 4500 | Grok Live failed on the box (see the serve log) |
| 1009 | A frame from the app over 256 KiB |
| 1000 | "Idle for too long": no frame from the app for 60 s (the app sends silence while muted) |

Optional settings in the root `config.yaml`:

```yaml
voice:
  grok_live:
    model: grok-voice-latest   # or HERMES_BOT_GROK_LIVE_MODEL in .env
    voice: eve
```

## Why a plugin of its own

- **Not `box-voice`:** that plugin is copied into bot profiles. At Hermes `eb729a56`, a dashboard plugin's
  WebSocket routes are refused (HTTP 501) for every profile except the one `hermes serve` started with. This one
  lives in the root `~/.hermes/plugins/` and serves the launch profile, where the SuperGrok sign-in is.
- **Not the call hub:** the hub holds server-side calls; here the phone holds the call and only needs xAI's
  credential added, which a dashboard route does with no new service or port.

## Deploy (Goku runs these)

Nothing here is deployed by the PR. `hermes-serve-desktop` and the BFF restarts are Goku's call.

1. Check the sign-in (read-only): `~/.local/bin/hermes auth status xai-oauth` should say `logged in`.
2. Install the plugin in the **root** home, not a profile:
   ```sh
   rsync -a --delete --exclude tests --exclude pytest.ini Tools/hermes-bot-grok-live/ oracle:~/.hermes/plugins/hermes-bot-grok-live/
   ```
3. Enable it: back up `~/.hermes/config.yaml`, then add `- hermes-bot-grok-live` under `plugins.enabled`.
4. Restart `hermes serve` so it mounts the plugin: `systemctl --user restart hermes-serve-desktop.service`.
   Note: the CLI on the box warns that a `hermes update` pulled new code without restarting the gateways. This
   restart also loads that code into `hermes serve`; check what was pulled first. `hermes-gateway.service` is not
   involved and needs no restart.
5. Deploy the BFF change (`Box/bff/server.mjs`) the usual way and restart `hermes-bot-bff.service`.
6. Check without starting a call:
   ```sh
   (set -a; . ~/.secrets/hermes-serve.env; curl -s -H "X-Hermes-Session-Token: $HERMES_DASHBOARD_SESSION_TOKEN" \
     http://127.0.0.1:9130/api/plugins/hermes-bot-grok-live/status)
   ```
   It should answer `available: true, auth: "subscription"`. Then pick Grok Live in Neo (Settings, Voice & Audio,
   Talk engine) and start a call: that is the first real (billed) session.

Rollback: remove it from `plugins.enabled`, restart `hermes-serve-desktop`; the BFF path then answers the
gateway's own refusal and the app falls back to Hermes Voice.

## Tests

```sh
cd Tools/hermes-bot-grok-live && python -m pytest -q
```

They run with pytest alone (a FastAPI stand-in is installed when FastAPI is missing) and in a Hermes venv. Nothing
reaches xAI: the upstream is scripted. The gate itself was checked against a throwaway `hermes serve` at
`eb729a56` (empty `HERMES_HOME`, no xAI credential), dialed the way the BFF does: `?token=` gives 4503 with the
sign-in hint, no token or a wrong one gives 4401, a foreign Origin gets HTTP 403.
