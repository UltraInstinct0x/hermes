"""Wakes Neo about a queued change, through the box's own push path.

The event goes to the BFF intake over loopback with the shared secret, exactly as ``hermes-bot-push``
sends its events: this file loads that plugin's ``core.py`` (its intake URL, secret file and poster)
rather than keeping a second copy of the contract. The BFF turns ``phone.changes`` into an alert
with Approve and Decline (a change that asks) or a silent background push (an add the person lets
Bots make without asking) for Neo on this box (``Box/bff/push-planner.mjs``). The title and summary
stay on the box: APNs gets kind-level text and ids, and the words only sealed for that one phone
(``Box/bff/phone-seal.mjs``).

A wake never fails the tool: no ``hermes-bot-push`` beside this plugin, no secret yet, or a BFF
that is down each cost one journal line, and the phone picks the change up when Neo next opens.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import threading
from pathlib import Path
from types import ModuleType
from typing import Any, Callable

logger = logging.getLogger("hermes.plugins.hermes_bot_phone")

PUSH_PLUGIN = "hermes-bot-push"
TITLES = {
    "add_event": "wants to add an event",
    "update_event": "has a calendar change",
    "delete_event": "wants to remove an event",
    "add_reminder": "wants to add a reminder",
    "update_reminder": "wants to change a reminder",
    "complete_reminder": "wants to complete a reminder",
    "delete_reminder": "wants to remove a reminder",
    "set_alarm": "wants to set an alarm",
    "set_timer": "wants to start a timer",
    "cancel_alarm": "wants to cancel an alarm",
    "run_shortcut": "wants to run a shortcut",
}

_core: ModuleType | None = None
_core_lock = threading.Lock()


def _home() -> Path:
    try:
        from hermes_constants import get_hermes_home

        return Path(get_hermes_home())
    except Exception:  # noqa: BLE001
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")


def push_core_candidates(here: Path, home: Path, root: Path) -> list[Path]:
    """Where ``hermes-bot-push`` can be installed: beside this plugin, in this profile, in the root, in
    any profile (the BFF's bot profile keeps it on the box)."""
    found = [here.parent / PUSH_PLUGIN / "core.py", home / "plugins" / PUSH_PLUGIN / "core.py",
             root / "plugins" / PUSH_PLUGIN / "core.py"]
    found += sorted((root / "profiles").glob(f"*/plugins/{PUSH_PLUGIN}/core.py"))
    return found


def load_push_core(candidates: list[Path]) -> ModuleType | None:
    global _core
    with _core_lock:
        if _core is not None:
            return _core
        for path in candidates:
            if not path.is_file():
                continue
            spec = importlib.util.spec_from_file_location("hermes_bot_phone_push_core", path)
            if spec is None or spec.loader is None:
                continue
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            _core = module
            return module
        return None


def build_event(change: dict[str, Any], profile: str) -> dict[str, Any]:
    return {"type": "phone.changes", "changeId": change["id"], "kind": change["kind"], "auto": bool(change["auto"]),
            "title": TITLES.get(change["kind"], "has a change for your phone"), "summary": change["summary"],
            "deviceId": change["device_id"], "expiresAt": int(change["expires_at"]), "profile": profile}


def make_wake(root: Callable[[], Path], *, spawn: Callable[[Callable[[], None]], None] | None = None,
              env: dict[str, str] | None = None) -> Callable[[dict[str, Any]], None]:
    """The wake the tools call after queueing. The post runs on a daemon thread: a slow BFF never
    holds up a turn."""
    here = Path(__file__).resolve().parent

    def start(work: Callable[[], None]) -> None:
        threading.Thread(target=work, name="hermes-bot-phone-wake", daemon=True).start()

    def wake(change: dict[str, Any]) -> None:
        home = _home()

        def send() -> None:
            try:
                core = load_push_core(push_core_candidates(here, home, root()))
                if core is None:
                    logger.warning("hermes-bot-phone: %s isn't installed on this box; the phone gets the change when "
                                   "Neo opens", PUSH_PLUGIN)
                    return
                secret = core.read_secret(core.secret_file(home, env))
                if not secret:
                    logger.warning("hermes-bot-phone: the BFF intake secret is not readable; no wake sent")
                    return
                event = build_event(change, core.bot_profile(home, env))
                if not core.post_event(event, url=core.intake_url(env), secret=secret):
                    logger.warning("hermes-bot-phone: the BFF did not accept the wake")
            except Exception as error:  # noqa: BLE001 — one journal line, never the secret
                logger.warning("hermes-bot-phone: wake not delivered (%s)", type(error).__name__)

        (spawn or start)(send)

    return wake


def wake_state(root: Path, home: Path) -> str:
    """For Neo's setup row: ``ready``, ``no_push_plugin`` or ``no_secret``."""
    here = Path(__file__).resolve().parent
    core = load_push_core(push_core_candidates(here, home, root))
    if core is None:
        return "no_push_plugin"
    try:
        return "ready" if core.read_secret(core.secret_file(home)) else "no_secret"
    except Exception:  # noqa: BLE001
        return "no_secret"
