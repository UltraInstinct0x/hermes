"""hermes-bot-fleet: first-class bot management for the Hermes Bot app.

Tools
  bot_create     create (or repair) a bot cloned from hermesbot with its own identity, verified from disk
  bot_list       list bots with model, mem0 agent_id, HERMES_PROFILE, create_dir, lineage and a clash flag
  bot_configure  change a bot after creation: role, title, model, skills, toolsets, MCP servers

All real work is in provisioning.py next to this file (plan bot-creation-plan-v1 section 4, kept in
the plugin so the hermes-agent fork carries no module for it). This file only parses tool args.
Previous version: __init__.py.pre-provision-<ts>.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))


def _prov():
    """Load provisioning.py by path (works whatever package name the plugin loader uses)."""
    # One module per plugin copy: under multi-profile hosting several profiles' copies load in one
    # process, and each copy must report its own owner (caller identity).
    path = os.path.join(_HERE, "provisioning.py")
    key = "hermes_bot_fleet_provisioning_" + hashlib.sha1(path.encode()).hexdigest()[:12]
    mod = sys.modules.get(key)
    if mod is None:
        spec = importlib.util.spec_from_file_location(key, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.modules[key] = mod
    return mod


def _json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


def _str(a, key):
    v = a.get(key)
    return "" if v is None else str(v).strip()


def _list(a, key):
    v = a.get(key)
    return [str(x) for x in v] if isinstance(v, list) else None


_CREATE_ARGS = {"name", "role", "title", "model", "provider", "confirm_expensive_model", "intro", "dry_run"}


def _bot_create(args, **_kw):
    a = args or {}
    unknown = sorted(k for k in a if k not in _CREATE_ARGS)
    if unknown:
        # Refuse instead of ignoring: an old-style clone_from (or a typo) must not silently become a
        # hermesbot clone the caller did not ask for.
        why = "every bot is cloned from hermesbot; clone_from is not supported" if "clone_from" in unknown else ""
        return _json({"ok": False, "stage": "validate", "detail": "unknown argument(s): %s%s" % (
            ", ".join(unknown), "; " + why if why else "")})
    try:
        res = _prov().provision_bot(
            name=_str(a, "name"), role=_str(a, "role"), title=_str(a, "title"),
            model=_str(a, "model"), provider=_str(a, "provider"),
            surface="chat", intro=True, intro_prompt=_str(a, "intro"),
            dry_run=bool(a.get("dry_run", False)),
            confirm_expensive_model=bool(a.get("confirm_expensive_model", False)))
    except Exception as e:  # never let a provisioning bug take the tool call down silently
        res = {"ok": False, "stage": "internal", "detail": "%s: %s" % (type(e).__name__, str(e)[:300])}
    return _json(res)


def _bot_list(_args, **_kw):
    try:
        return _json(_prov().list_bots())
    except Exception as e:
        return _json({"ok": False, "detail": "%s: %s" % (type(e).__name__, str(e)[:300])})


def _bot_configure(args, **_kw):
    a = args or {}
    try:
        res = _prov().configure_bot(
            name=_str(a, "name"), owner_asked=bool(a.get("owner_asked", False)),
            role=_str(a, "role") or None, title=_str(a, "title") or None,
            model=_str(a, "model") or None, provider=_str(a, "provider") or None,
            disabled_skills=_list(a, "disabled_skills"), enabled_toolsets=_list(a, "enabled_toolsets"),
            enabled_mcp_servers=_list(a, "enabled_mcp_servers"),
            confirm_expensive_model=bool(a.get("confirm_expensive_model", False)))
    except Exception as e:
        res = {"ok": False, "stage": "internal", "detail": "%s: %s" % (type(e).__name__, str(e)[:300])}
    return _json(res)


def register(ctx) -> None:
    ctx.register_tool(
        name="bot_create", toolset="hermes_bot_fleet", emoji="\U0001f916", handler=_bot_create,
        schema={
            "name": "bot_create",
            "description": (
                "Create a new bot (Hermes profile) in one call. It always clones hermesbot, gives the bot its own "
                "identity (own .env pins, mem0 agent_id, skills folder with the fleet skill, vault folder, BOARD card), "
                "sets the model, adds the role to its SOUL, sends its first message, and returns what was verified "
                "on disk. Any provider in the Hermes model catalog works (e.g. opencode-go, deepseek, anthropic); "
                "empty model and provider mean hermesbot's current model. Refuses name clashes and lists them. "
                "Limits: 3 creates per creator per hour, 20 bots total. Use it directly when the owner asks for a "
                "bot; do not ask for approval for the bot itself. A guarded (expensive or data-policy) or contributor model "
                "needs the owner's yes and confirm_expensive_model=true. Messaging channels are never cloned. "
                "Calling it again with the same name repairs a partial create."),
            "parameters": {"type": "object", "properties": {
                "name": {"type": "string", "description": "lowercase letters and digits, 2-24 chars, e.g. orchestrator"},
                "role": {"type": "string", "description": "what the bot is for and how it behaves, one paragraph. It becomes the roster description every other bot reads when choosing who to message, so state what to ask this bot and when."},
                "title": {"type": "string", "description": "roster name shown in the app and the vault folder (015) Agents/<title>; default the capitalized name"},
                "model": {"type": "string", "description": "model id from the provider's catalog; default: hermesbot's model"},
                "provider": {"type": "string", "description": "Hermes provider id, e.g. opencode-go, deepseek, anthropic; default: hermesbot's provider. 'provider/model' in model also works"},
                "confirm_expensive_model": {"type": "boolean", "description": "set only after the owner confirmed a guarded or contributor model"},
                "intro": {"type": "string", "description": "optional first prompt; default asks the bot to introduce itself"},
                "dry_run": {"type": "boolean", "description": "run the checks (name, limits, clashes, model) and return the plan without creating anything"},
            }, "required": ["name", "role"], "additionalProperties": False},
        })
    ctx.register_tool(
        name="bot_list", toolset="hermes_bot_fleet", emoji="\U0001f5c2", handler=_bot_list,
        schema={"name": "bot_list",
                "description": "List bots (profiles) with model, mem0 agent_id, HERMES_PROFILE, skills create_dir, created_by, a clash flag, and gateway state.",
                "parameters": {"type": "object", "properties": {}}})
    ctx.register_tool(
        name="bot_configure", toolset="hermes_bot_fleet", emoji="\U0001f6e0", handler=_bot_configure,
        schema={
            "name": "bot_configure",
            "description": (
                "Change an existing bot after creation: role (rewrites its SOUL role section and roster description), "
                "title, model/provider (validated against the catalog), disabled_skills, enabled_toolsets, "
                "enabled_mcp_servers (replace semantics). Backs up every file it edits. Refuses the root profile, "
                "hermesvoice, hermesbot and the calling bot itself (hermesbot only with owner_asked=true when the "
                "owner asked). An expensive or data-policy-guarded model needs confirm_expensive_model=true."),
            "parameters": {"type": "object", "properties": {
                "name": {"type": "string", "description": "the bot to change"},
                "role": {"type": "string"},
                "title": {"type": "string"},
                "model": {"type": "string", "description": "empty keeps the current model"},
                "provider": {"type": "string", "description": "empty keeps the bot's current provider"},
                "disabled_skills": {"type": "array", "items": {"type": "string"}},
                "enabled_toolsets": {"type": "array", "items": {"type": "string"}, "description": "empty list clears the pin"},
                "enabled_mcp_servers": {"type": "array", "items": {"type": "string"}},
                "confirm_expensive_model": {"type": "boolean"},
                "owner_asked": {"type": "boolean", "description": "hermesbot only: the owner explicitly asked for this change to hermesbot or to the caller itself"},
            }, "required": ["name"]},
        })
