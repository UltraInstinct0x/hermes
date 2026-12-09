# box-voice (Hermes plugin)

Moved from hermes-bot-app@c2862193 on 2026-12-09.

Streaming STT (sherpa-onnx Zipformer, `zipformer-stt` on 127.0.0.1:8851; Nemotron 3.5 TR/EN, `nemotron-stt` on
127.0.0.1:8853, env `BOX_VOICE_NEMOTRON_PORT`) and TTS (EMA, `ema-tts` on 127.0.0.1:8852) for Hermes, plus the **transcript alias table**. A copy of the plugin as deployed under
`~/.hermes/profiles/<profile>/plugins/box-voice` (the copies in `hermesbot`, `hermesvoice` and
`hermesvoice-test` were byte-identical when this was imported).

## STT providers

| `stt.provider` | service | port | model label |
|---|---|---|---|
| `zipformer` | `zipformer-stt` | 8851 | `duxx/turkish-stt-zipformer` |
| `nemotron` | `nemotron-stt` | 8853 | `nvidia/nemotron-3.5-asr-streaming-0.6b` |

Both speak the same loopback wire protocol and share one session class, the alias correction and the file
`transcribe()` path. `nemotron` always reports `streaming_capable` and sends the requested language as an optional
first `L` frame. The service, its unit and a timing probe live in `services/` (see `services/README.md`).

## Transcript alias table

The recognizer spells words as they sound in Turkish: `çat sayfasını aç` for "chat sayfasını aç",
`botasor`, `süper sayen nokta dev`. Hotwords do not fix that; a small reviewed table applied to the **final**
transcript does. One table on the box serves every client.

| piece | where |
| --- | --- |
| the table (data) | `data/aliases.json`, deployed to `~/turkish-stt/aliases.json` (override: `BOX_VOICE_ALIASES`) |
| engine, validator, loader | `aliases.py` (stdlib only; also a CLI: `python3 aliases.py validate [table]`) |
| applied to finals | `ZipformerProvider` session `finalize()` in `__init__.py` |
| served to clients | `GET /api/plugins/box-voice/aliases` (`dashboard/manifest.json`, `dashboard/plugin_api.py`), behind the gateway's normal auth |
| client engine | `src/features/voice-engine/transcript-aliases.ts` (same algorithm; `tests/alias-vectors.json` holds both to the same answers) |
| growth path | `tools/propose_aliases.py` |

Rules: `contextual` (a word in `from` changes only when the next word is in `before`, so "my cat is sleeping",
"fed faiz oranını", "cad çizimini gönder" stay untouched) and `phrase` (whole-word phrase). Matching ignores case and
Turkish diacritics, so rules are plain ASCII. Every rule carries `examples` and `negatives`; the validator runs them,
and checks the table is **idempotent** (applying it to its own output changes nothing), so a correction applied twice
cannot compound. A table that fails validation is never served or applied; a bad edit keeps the last good table in
memory and logs why. The provider reloads the file when it changes (mtime), no restart.

### How a client learns a correction happened

The stock gateway forwards only `transcript` and `provider` of a plugin's final result
(`hermes_cli/web_routers/audio.py`, `transcribe_stream_ws`). So the provider reports through both:

1. result keys `raw_transcript`, `aliased`, `alias_rules`, `alias_table`: forwarded only with
   `gateway-patch/audio-final-extras.patch` (4 lines in `audio.py`, tested against the live file);
2. the provider name: `<provider>+alias(<table version>)[:rule,rule]`, which the stock gateway always forwards.
   Switch off with `BOX_VOICE_ALIAS_SIGNAL=none` (name stays `zipformer`). Kill switch for the whole feature:
   `BOX_VOICE_ALIASES_ENABLED=0`.

Without the patch the client knows *that* and *which rules* but not the raw words; with it, also the raw words
(the bubble toggle shows them and the voice agent's note quotes them). The client uses whichever it gets
(`electron/local-voice/server-alias.mjs`) and never runs its own table on an utterance the box already processed.

### How the Mac gets the table (options considered)

The Mac's local Nemotron never goes through the box, so it needs the table itself.

| option | verdict |
| --- | --- |
| plugin route `GET /api/plugins/box-voice/aliases` | **chosen.** Plugin-only (a `dashboard/manifest.json` with an `api` file; the host mounts it under `/api/plugins/box-voice/`, hot-mounts it on first request, and puts it behind the same session token as every other REST read). Tested on a throwaway serve: 200 with `ETag`, 304 on `If-None-Match`, 401 without the token, a new table picked up without a restart. No core change, no new port. |
| a gateway JSON-RPC method | needs a core change in `hermes serve`; nothing a plugin can register there. Rejected. |
| a file the existing channels already carry (BFF, profile sync) | no channel carries arbitrary plugin files to the Mac today. Rejected. |
| the table bundled in the app only | works offline, stale until the next build; kept as the **fallback** (the app bundles this very file). |

The app asks once when a call starts (`electron/local-voice/alias-sync.mjs`), conditionally, keeps the last good table on
disk per box, and validates it (`parseAliasTable`) before use; anything that fails validation leaves the bundled table in force.

### Growth path

```
python3 tools/propose_aliases.py pairs.tsv --hotwords ~/turkish-stt/hotwords.txt --json proposal.json
```

`pairs.tsv`: `what the recognizer heard<TAB>what was meant` (or JSONL `{"raw","meant"}`). It aligns word by word,
counts candidates, checks collisions (the same words meant as written elsewhere), validates every proposal against the
current table and prints a report. **It never edits the table, restarts anything or calls a model.** Copy what you
accept into `data/aliases.json`, rename the ids, add real negatives, then `python3 aliases.py validate data/aliases.json`.

### Deploy (the owner does this)

```
scp Tools/box-voice/data/aliases.json oracle:turkish-stt/aliases.json          # table; takes effect on the next utterance
for p in hermesbot hermesvoice; do                                             # code, per profile that uses zipformer
  rsync -a --exclude tests --exclude services --exclude __pycache__ Tools/box-voice/ oracle:.hermes/profiles/$p/plugins/box-voice/
done
# optional, for the raw words: apply gateway-patch/audio-final-extras.patch to ~/.hermes/hermes-agent (patch -p1)
# then restart hermes-serve (and any gateway that serves voice); plugin code is read at process start
```

Tests: `python3 -m unittest discover -s Tools/box-voice/tests -v` (the route test needs fastapi and httpx: run it with the
Hermes venv on the box).
