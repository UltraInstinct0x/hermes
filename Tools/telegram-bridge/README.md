# telegram-bridge — Telegram as a surface of the single Bot Chat

Moved from hermes-bot-app@c2862193 on 2026-12-09.

A Hermes **plugin package** that makes Telegram a *surface* of each bot's one canonical
**Bot Chat** session, never a second conversation. It lives in the profile's plugins
directory on the box (`~/.hermes/profiles/hermesbot/plugins/`), **not** in the
`hermes-agent` checkout, so `hermes update` cannot overwrite it (spec A20).

## What it intercepts

| Hook | When it fires | What this plugin does |
|------|---------------|-----------------------|
| `pre_gateway_dispatch` | once per non-internal inbound event, **before auth/pairing** (`gateway/run_inbound.py:270`) | proves the sender is the owner, delivers the text into the Bot Chat, returns `{"action":"skip"}` so **no `agent:<profile>:telegram:dm:*` session is created** |
| `on_stream_end` | when an LLM stream finishes (`agent/stream_delivery.py:296`, payload carries `session_id`, `turn_id`, `final_text`) | if `session_id` is the Bot Chat compression tip, mirrors the reply to the owner's Telegram chat, silenced while a presence surface is fresh |

Cron/proactive: a job delivers into the Bot Chat with `deliver: bot-chat:hermesbot`
(spec A9); the resulting Bot Chat reply is mirrored to Telegram by the same outbound
path. **Never** also list `telegram:<chat>` on the same job — that double-delivers the
raw cron text (spec C). Only the Bot Chat's *reply* is mirrored, never raw cron output.

The inbound delivery reuses the documented lanes (no re-implementation of the mailbox):
- live Bot Chat owner → `tools.bot_live_delivery.deliver_to_live_owner` (durable
  at-most-once mailbox; `bot_live_delivery.py:197`);
- no live owner (app closed) → the deferred/CLI lane: a real Bot Chat turn whose command
  mirrors `cron/scheduler_delivery.py:900-925`
  (`hermes chat --in ~ -c "Bot Chat" --create-if-missing -Q --query-file`).

Both lanes persist into the same Bot Chat session, so the single-source-of-truth
invariant holds either way. Owner decision: an offline desktop still routes Telegram
messages into the Bot Chat and replies come back to Telegram with normal notifications.

While a delivery is in flight the plugin sends the Telegram `sendChatAction(typing)`
action to the owner chat immediately and repeats it every ~4 s from a daemon thread
(`typing_indicator.py`, bounded and fail-safe). The live lane's reply is mirrored by `on_stream_end`
as before. The **deferred/CLI lane has no stream hook in this process**, so `deliver.py`
captures the reply from the subprocess stdout (`parse_cli_reply`, mirroring
`cron/scheduler_delivery.py`'s banner/trailer filter) and, when present, sends it to
Telegram directly through `outbound.mirror_cli_reply` — same presence rule, same ledger,
keyed on `deliver_id_for(...)` so a replayed inbound cannot double-post. Unparseable
stdout is never guessed: it is logged with the raw tail and nothing is sent.

## Fail-closed rule (owner proof)

The owner Telegram chat id is read, in order, from:

1. `HERMES_BOT_OWNER_TELEGRAM_ID` (env), then
2. `TELEGRAM_HOME_CHANNEL` (env), then
3. the profile's telegram `home_channel`.

It is **never hardcoded**. An event is delivered only when it is a Telegram `dm`, not a
bot, and **both** `source.user_id` and `source.chat_id` equal the owner id. Anything
else — unknown owner, group/channel, forwarded/edited sender, bot, missing id — is
**ignored** (`{"action":"skip"}`), never delivered and never offered a pairing code
(owner decision F5). A non-Telegram platform is left untouched (`allow`). A delivery
failure still returns `skip` so the Telegram session is never created, and the failure is
logged into the Bot Chat.

## Secrets are not accepted in Telegram

Telegram has no secure channel. The Hermes gateway asks for a secret (`secret` request) or a connection form
(`manage_connections`) only on clients that can show a masked field (the iPhone app, the desktop app); this plugin never
sees those requests. A message from the owner that contains a well-known credential shape (provider keys such as `ghp_`,
`sk-`, `xox`, `AKIA`, a private-key block, a Telegram bot token) is therefore **not delivered** into the Bot Chat: the
owner is told plainly to use the app, the text is never logged (`TB-INBOUND-SECRET-HELD` carries no text), and the event is
skipped. This is a conservative net for the obvious cases, not a classifier; the real answer is the app's masked card.

## Presence contract (shared; read-only here)

The plugin only **reads** this file; the desktop app is the single writer.

```
$HERMES_HOME/runtime/presence.json     # HERMES_HOME = the hermesbot profile home
{"surfaces": {"desktop": <epoch seconds>, "phone": <epoch seconds>}}
```

- `fresh = (now - ts) <= 90` seconds (owner decision F2).
- **ANY** surface fresh ⇒ a Telegram mirror send is **silent** (owner decision F4).
- Missing / unreadable / corrupt file, or a stale surface ⇒ **nobody present** ⇒ the
  send **rings** (normal notification).

The notification flag rides the adapter `metadata`: silent sends carry
`disable_notification`, ringing sends carry `notify=True` — in `important` mode the send
is silent by default and `notify` is what rings (`plugins/platforms/telegram/adapter.py:891-896`).

Sends go through the ADAPTER OF THE PROFILE THE TURN BELONGS TO
(`runner._authorization_adapter(platform, scope profile)`); a secondary profile never
borrows the default bot.

## Install (on the Oracle box, profile `hermesbot`)

1. Build the archive without macOS metadata (no `._` files, no `__MACOSX`):
   `COPYFILE_DISABLE=1 tar -czf telegram-bridge.tgz -C box telegram-bridge`, copy it to
   the box and extract it into `~/.hermes/profiles/hermesbot/plugins/`.
2. Enable it in the profile config (T8 — see `config.snippet.yaml`):
   `plugins.enabled: [telegram-bridge]`, and make cron jobs use
   `deliver: bot-chat:hermesbot` (no job also lists `telegram`).
3. Pin the owner id (`HERMES_BOT_OWNER_TELEGRAM_ID`, or `TELEGRAM_HOME_CHANNEL`) in the
   environment or the systemd drop-in `hermes-gateway.service.d/telegram-bridge-owner.conf`.
4. Restart ONLY the gateway unit so the plugin loads:
   `export XDG_RUNTIME_DIR=/run/user/$(id -u)` then
   `systemctl --user restart hermes-gateway.service`.
5. Read `hermes logs gateway -n 200`: it must show `telegram-bridge self-check: ...`.

> Multiplex-safe: the bridge resolves the profile and bot token from the ACTIVE turn
> scope (context-local Hermes home + per-turn secret scope); it never uses the
> process-global active profile or the process `os.environ` token as its source.

Mac bots (`default`/Skynet, `freeworker`, `poke-mac`) stay without Telegram: a sleeping
Mac cannot answer reliably, so a bot that needs Telegram moves to the box. The plugin is
profile-generic either way.

`tests/probe_live_telegram_bridge.py --deploy-check` prints this checklist and performs
nothing.

## Rollback

Remove the plugin and its enabled entry, then restart the same unit:

```
rm -rf ~/.hermes/profiles/hermesbot/plugins/telegram-bridge
# drop telegram-bridge from plugins.enabled
export XDG_RUNTIME_DIR=/run/user/$(id -u)
systemctl --user restart hermes-gateway.service
```

Confirm an owner DM no longer creates a Telegram session lane. Nothing under
`hermes-agent` is touched either way, and no other service is restarted.

## Reading the logs (spec S09)

Every failure that used to be swallowed is one warning:
`telegram-bridge: code=<CODE> [field=value ...] cause=<one line>`. The cause is the
exception class and message on one line, scrubbed of any token and cut to 200 characters.
Codes: `TB-TYPING-SEND`, `TB-TYPING-STOP`, `TB-TYPING-NOTOKEN`, `TB-INBOUND-NONOWNER`,
`TB-INBOUND-RATE`, `TB-INBOUND-DUP`, `TB-INBOUND-DELIVER`, `TB-OWNER-CONFIG`,
`TB-OWNER-RESOLVE`, `TB-PROFILE`, `TB-TOKEN`, `TB-MIRROR-IMPORT`, `TB-MIRROR-WRITE`,
`TB-SEND`, `TB-SEND-ADAPTER`, `TB-SEND-ONESHOT`, `TB-STREAM`, `TB-CLI-MIRROR`, `TB-HOOK`,
`TB-PRESENCE-READ`, `TB-PRESENCE-CORRUPT`, `TB-PRESENCE-SKEW`, `TB-BOTCHAT-DB`.

At load the plugin logs one line:
`telegram-bridge self-check: profile=<name or ?> owner_id=<present|MISSING> token=<present|MISSING> presence_file=<present|MISSING> home=<path>`.
It reports presence only, never the token or the owner id.

Behaviour added in 0.2.0:
- Non-owner senders are dropped with a counted `TB-INBOUND-NONOWNER` line (no message text).
- Rate limit: 20 owner messages per rolling 60 s per chat (`MAX_INBOUND_PER_MINUTE`).
- Idempotency: the Telegram `platform_update_id` first, then `chat_id::message_id`; a
  replay logs `TB-INBOUND-DUP` and delivers nothing. The key is recorded only after a
  successful delivery, so a failed one can be retried.
- Ordering: owner deliveries for one chat hold a per-chat lock for the whole delivery.
- Replies longer than 4096 UTF-16 units are split losslessly (at the last newline in the
  window, else hard) and sent as ordered chunks; text is passed to the sender unchanged
  (no escaping, no `parse_mode`).
- A caption-less photo or file arrives in the Bot Chat as `[telegram media: <type>]`;
  `MEDIA:` lines in a reply are stripped and a local path is never posted. A reply that is
  only `MEDIA:` lines sends nothing (`media-only`).
- Presence: a stamp more than 5 s in the future is not fresh (`TB-PRESENCE-SKEW`). The
  plugin keeps `<=` 90 s; the BFF writer's own check is strict `<` and is not changed.

## Guardrails (do not weaken)

- `/resume`'s ownership rule and the session-key derivation are core and untouched
  (spec A3/A1).
- No second Bot Chat conversation on Telegram: owner DMs never create a Telegram session.
- No write under `hermes-agent`; this package lives only in the profile home.

## Tests

Pure-logic unit tests (no gateway, no network, no state.db):

```
python -m pytest Tools/telegram-bridge/tests -q
```

The suite installs tiny fakes of the Hermes core symbols from `tests/fake_hermes/`, so it
needs no Hermes source tree and makes no network call. `python3 -m unittest discover -s
Tools/telegram-bridge/tests -t Tools/telegram-bridge/tests` runs the pytest-free smoke tests.

They cover the owner proof + skip decision (D1), live-vs-CLI routing (D2/T3), Bot Chat
tip detection (D2/T4), presence boundaries (D3/T6), the outbound mirror and
`disable_notification` choice (D4/T5), and turn-id idempotency (D5).
