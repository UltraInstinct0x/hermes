"""vault_save_secret: masked prompt -> Bitwarden item. The secret never touches the chat."""
from __future__ import annotations

import base64
import json
import re
import subprocess
from typing import Any

SCHEMA = {
    "name": "vault_save_secret",
    "description": (
        "Ask the user, in a masked box, for an API key or bot token and save it as a Bitwarden item. "
        "Use when the user wants a secret stored (e.g. a Telegram bot token) and no login page exists. "
        "Never ask for or repeat the value in chat. Needs Bitwarden unlocked (browser_vault unlock first)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "label": {"type": "string", "description": "Item name, e.g. 'Telegram @example_bot token'."},
            "account": {"type": "string", "description": "Short account/bot name stored as the username, e.g. '@example_bot'."},
        },
        "required": ["label"],
    },
}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "secret"


def _handler(args: dict, **_kw: Any) -> str:
    from agent.vault_backends import enabled_backends
    

    label = str(args.get("label") or "").strip()
    account = str(args.get("account") or "").strip()
    if not label:
        return json.dumps({"success": False, "error": "label is required"})
    backend = next((b for b in enabled_backends() if getattr(b, "name", "") == "bitwarden"), None)
    if backend is None:
        return json.dumps({"success": False, "error": "Bitwarden backend is not enabled"})
    if not backend.is_unlocked():
        return json.dumps({"success": False, "error_type": "locked",
                           "error": "Bitwarden is locked. Call browser_vault action=unlock backend=bitwarden first."})
    # Token/API-key box: the same masked single-field "secret" request Hermes uses for API keys.
    # The value stays in this function; it goes to Bitwarden, never to .env or the chat.
    try:
        from gateway.session_context import get_session_env
        from tui_gateway.server import _ask
        owner_sid = get_session_env("HERMES_UI_SESSION_ID")
    except Exception:
        _ask, owner_sid = None, ""
    if _ask is None or not owner_sid:
        return json.dumps({"success": False, "error_type": "prompt_unavailable",
                           "error": "This surface cannot show a masked box. Ask the user to add it in Bitwarden by hand."})
    value = _ask("secret", owner_sid, {"prompt": "%s: paste the token or key. It is saved to Bitwarden only." % label,
                                       "env_var": "BITWARDEN_SECURE_NOTE"})
    answer = {"password": value} if value else None
    origin = f"secret://{_slug(label)}"
    if not answer or not answer.get("password"):
        return json.dumps({"success": False, "error_type": "save_declined",
                           "error": "The user declined. Do not ask again this turn."})
    try:
        item = {
            "type": 2, "name": label, "secureNote": {"type": 0},
            "notes": str(answer["password"]),
            "fields": [{"name": "account", "value": account or str(answer.get("identifier") or ""), "type": 0}],
        }
        enc = base64.b64encode(json.dumps(item).encode()).decode()
        from agent.vault_backends import unlock as _unlock
        token = _unlock.get_session_token(backend.name)
        proc = subprocess.run([str(backend._bw()), "create", "item", "--nointeraction"], input=enc,
                              env=backend._env(token), capture_output=True, text=True, timeout=60, check=False)
        if proc.returncode != 0:
            return json.dumps({"success": False, "error_type": "save_failed",
                               "error": (proc.stderr or "bw failed")[:160].replace(str(answer["password"]), "***")})
        subprocess.run([str(backend._bw()), "sync", "--nointeraction"], env=backend._env(token),
                       capture_output=True, text=True, timeout=60, check=False)
        return json.dumps({"success": True, "label": label, "origin": origin, "backend": "bitwarden"})
    except Exception as exc:  # never echo the value
        return json.dumps({"success": False, "error_type": "save_failed", "error": type(exc).__name__})
    finally:
        answer.clear()


def register(ctx: Any) -> None:
    ctx.register_tool(name="vault_save_secret", toolset="desktop_ui", schema=SCHEMA, handler=_handler, emoji="\U0001F510")
