# hermes-bot-clipboard (box plugin)

Moved from hermes-bot-app@c2862193 on 2026-12-09.

Adds **one** tool, `clipboard_bridge`, to the `desktop_ui` toolset of the profile it is
enabled in. It moves a clipboard value between the owner's Mac and the box (the Oracle host
the Hermes Bot / "Screen" runs on), in either direction.

The plugin runs **on the box**. The Mac is reached over the ssh entry point the profile
already uses for its `mcp_servers.mac-cua` entry:

```
ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$CLIPBOARD_MAC_HOST" \
    "$CLIPBOARD_MAC_DRIVER" mcp
```

That is a JSON-RPC stdio MCP server. This plugin speaks it as a one-shot client: it writes
`initialize`, `notifications/initialized`, then `tools/call`, closes stdin and reads the
replies. `clipboard_read` and `clipboard_write` are the two tools used.

## The tool

| param | values | notes |
|---|---|---|
| `action` | `sync` \| `status` \| `start_display` | default `sync` |
| `direction` | `mac_to_box` \| `box_to_mac` \| `status` | required when `action=sync` |
| `kind` | `text` \| `image` \| `file` | default `text` |
| `path` | absolute path | required for image/file from the Mac; a box path for box_to_mac (optional for image) |
| `preview` | bool | default `false`; when `true` returns the first 120 chars of moved **text** |

`action=sync` (default) moves a value in the given `direction` (as below). `action=status`
reports the environment without moving anything. `action=start_display` starts this profile's
on-demand Bot Desktop.

### The three box paths (in detection order)

The box side of a **text** move tries these in order, at call time:

1. **`xclip` with a display** — when a DISPLAY is resolvable. The environment is the process
   env, then the profile's published Bot Desktop env
   (`tools.bot_desktop.runtime.published_env()`), then the `bot-desktop/env` file
   (explicit `CLIPBOARD_BOX_ENV`, else `$HERMES_HOME/bot-desktop/env`, else
   `~/.hermes/bot-desktop/env`). `xclip -selection clipboard -i` / `-o` runs with that
   DISPLAY/XAUTHORITY. This is preferred whenever a display exists.
2. **The box's own cua-driver** — when `xclip` reports it cannot open a display **and** the
   box cua-driver daemon is running (`cua-driver status` exits 0). The plugin discovers the
   binary by globbing `~/.hermes/tools/cua-driver-*/*/cua-driver` (then
   `~/.hermes/tools/cua-driver-*/cua-driver`, then `PATH`) — never a hardcoded version — and
   calls `clipboard_read` / `clipboard_write` over the same stdio MCP transport, proxying to
   the daemon socket at `~/.cache/cua-driver/cua-driver.sock` when it exists.
3. **Honest failure** — neither path worked: the error names both steps
   (`xclip could not open a display …; box cua-driver fallback: …`).

> Reality check (verified live on the box): cua-driver's own clipboard also needs an X
> display — it answers
> `Clipboard read is unavailable: $DISPLAY variable not set and no value was provided explicitly`
> without one. So path 2 only helps when the daemon already holds a display (it is spawned by
> `computer_use` with the Bot Desktop env). When *no* display exists at all the working move is
> to run `action=start_display` first, then retry — which is what the error text says.

**Browser-typing fallback.** When the box clipboard genuinely cannot be reached (no display
and no cua-driver), a value can still be delivered by typing it into a page/app on the Bot
Desktop through `computer_use` once the screen is up; this plugin does not do that, it only
reports the failed step so the agent can choose that route. Prefer `start_display` + a retry.

### mac_to_box
- `text`: reads the Mac clipboard (`clipboard_read include_text=true`) and writes the box
  clipboard through the box ladder above (`written_via` = `xclip` | `cua-driver`).
- `image`/`file`: `path` is an absolute path **on the Mac**. The bytes are read over ssh
  (`cat <path>`) and written to the box clipboard (`xclip -t image/png -i` / `-t
  text/uri-list`). These need a display; if xclip cannot open one the error says so.

### box_to_mac
- `text`: reads the box clipboard through the box ladder (`read_via`) and writes the Mac
  clipboard (`clipboard_write {text}`).
- `image`: dumps the box clipboard to a temp PNG with
  `xclip -selection clipboard -t image/png -o > /tmp/...` (or uses `path` if given),
  copies it to a Mac temp path over ssh, then calls `clipboard_write {image_path}`.
- `file`: same, with `path` a box file and `clipboard_write {file_path}`.

### status (also `action=status`)
Reports `reachable` (Mac ssh path), the Mac's available clipboard `types` and
`mac_text_chars`, and on the box: `box_display` and `box_display_live` (the X socket exists),
`box_env_file` (the env file sourced, or null), `box_driver_path` and `box_driver_running`
(the box's own cua-driver), the `box_text_chars`, and which route served the read
(`box_clipboard_via`). It **never returns content**.

### start_display (also `action=start_display`)
Starts the on-demand Bot Desktop the same way the app does:
`tools.bot_desktop.runtime.start()` in-process — the exact call behind the Desktop pane's
Start button and `hermes computer-use screen start`. If that module is unavailable it falls back
to the same command through the hermes CLI. If neither path exists the result names what is
missing rather than inventing a start method. On success it reports `started_via`, the
`display`, and `display_live`.

## Honesty rules
- Clipboard **content is never returned** beyond the opt-in `preview` (first 120 chars) for
  text. `status` returns lengths only.
- Every failure returns a `tool_error` naming the failed step: `ssh`, `initialize`,
  `tools/call`, `box-clipboard` or `box-cua-driver` — never a stack trace.
- `xclip` failures that are *not* display errors (e.g. an empty clipboard) are **not**
  retried through the cua-driver: an empty clipboard is reported as empty.
- The image/file caveat: `xclip` cannot hand out a path, so for `box_to_mac` image/file the
  plugin materialises the box clipboard into a box temp file **and copies the bytes to the
  Mac over ssh** before `clipboard_write` sees them. A path that exists only on one side is
  never passed to the other. If the box clipboard has no `image/png`, that is reported as an
  honest error rather than a silent no-op.
- SSH host keys are **not** accepted silently: the plugin surfaces any ssh `Warning`/
  `Permanently added ...` line in `notes`. Default ssh options match the profile
  (`BatchMode=yes`, `StrictHostKeyChecking=no`).

## Configuration (env, read per call)

| env | default |
|---|---|
| `CLIPBOARD_MAC_SSH` | `ssh` |
| `CLIPBOARD_MAC_HOST` | *(required, no default: `<user>@<mac-tailnet-address>`, see `env.example`)* |
| `CLIPBOARD_MAC_DRIVER` | *(required, no default: `/Users/<user>/.local/bin/cua-driver`)* |
| `CLIPBOARD_SSH_OPTS` | `-o BatchMode=yes -o StrictHostKeyChecking=no` |
| `CLIPBOARD_BOX_XCLIP` | `xclip` |
| `CLIPBOARD_BOX_SELECTION` | `clipboard` |
| `CLIPBOARD_BOX_ENV` | *(unset — auto: `$HERMES_HOME/bot-desktop/env`, else `~/.hermes/bot-desktop/env`)* |
| `CLIPBOARD_BOX_DRIVER` | *(unset — auto: glob `~/.hermes/tools/cua-driver-*/*/cua-driver`)* |
| `CLIPBOARD_BOX_DRIVER_SOCKET` | `~/.cache/cua-driver/cua-driver.sock` |
| `CLIPBOARD_BOX_DRIVER_NAME` | `cua-driver` (PATH fallback) |
| `CLIPBOARD_HERMES_BIN` | `hermes` |
| `CLIPBOARD_BOX_TMPDIR` / `CLIPBOARD_MAC_TMPDIR` | `/tmp` |
| `CLIPBOARD_TIMEOUT_S` | `30` |

## Install (Oracle, profile hermesbot)
```
COPYFILE_DISABLE=1 tar -czf hermes-bot-clipboard.tgz -C box hermes-bot-clipboard
scp hermes-bot-clipboard.tgz oracle:/tmp/ && \
  ssh oracle 'tar -xzf /tmp/hermes-bot-clipboard.tgz -C ~/.hermes/profiles/hermesbot/plugins/'
# add `- hermes-bot-clipboard` under plugins.enabled in ~/.hermes/profiles/hermesbot/config.yaml
# restart the process that runs desktop turns:
ssh oracle 'systemctl --user restart hermes-serve.service'
```

The plugin is tar-deployable: it uses only `$HOME`/`HERMES_HOME` and the glob above, so no
absolute paths outside this document need editing.

## Rollback
Remove the directory and the `plugins.enabled` entry, then restart the same unit:
```
ssh oracle 'rm -rf ~/.hermes/profiles/hermesbot/plugins/hermes-bot-clipboard && \
  systemctl --user restart hermes-serve.service'
```

## Tests
```
python3 -m pytest Tools/hermes-bot-clipboard -q
```
Tests use fakes only: the ssh MCP server, `xclip`, the box's own cua-driver (status +
MCP-over-stdio) and the ssh file transfers are all served by a fake `_run` subprocess seam.
No network, no ssh, no real clipboard is touched.
