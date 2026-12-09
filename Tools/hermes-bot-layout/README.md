# hermes-bot-layout (box plugin)

Moved from hermes-bot-app@c2862193 on 2026-12-09.

Adds `app_layout` to the `desktop_ui` toolset of the profile it is enabled in. The tool
description IS `grammar.txt`, so the bot sees the layout grammar on every desktop turn even when
it never loads the `hermes-bot-app-use` skill.

## Single source of truth
- Contract (long form): `docs/guide/bot-layout-grammar.md`
- Bot-facing compact form: `Tools/hermes-bot-layout/grammar.txt` (this tool's description)
- Parser: `src/lib/runtime-store.ts` `parseUiLayoutPreset`
Change all three in ONE commit. The verb list in `__init__.py` (`_VERBS`) must match the parser.

## Install (Oracle, profile hermesbot)
```
COPYFILE_DISABLE=1 tar -czf hermes-bot-layout.tgz -C box hermes-bot-layout
scp hermes-bot-layout.tgz oracle:/tmp/ && ssh oracle 'tar -xzf /tmp/hermes-bot-layout.tgz -C ~/.hermes/profiles/hermesbot/plugins/'
# add `- hermes-bot-layout` under plugins.enabled in ~/.hermes/profiles/hermesbot/config.yaml
# restart the process that runs desktop turns: systemctl --user restart hermes-serve.service
```

## Rollback
Remove the directory and the enabled entry, restart the same unit.
