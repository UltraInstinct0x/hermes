"""Fakes for the bridge hook payloads, copied from the real shapes.

- ``MessageEvent`` / ``SessionSource``: ``gateway/platforms/event.py:45``,
  ``gateway/session.py:66``. ``pre_gateway_dispatch`` kwargs are ``event, gateway,
  session_store`` (``hermes_cli/plugins.py:136-139``; fire site
  ``gateway/run_inbound.py:270``).
- ``on_stream_end`` payload: ``turn_id, iteration, session_id, model, provider,
  surface, final_text, finished, error`` (``agent/stream_delivery.py:283-296``).
- SessionDB-like: ``get_session_by_title`` (``hermes_state_titles.py:186``) and
  ``get_compression_tip`` (``hermes_state_compression.py:749``).
"""

from __future__ import annotations


class FakeSource:
    """Minimal SessionSource (gateway/session.py:66): platform, chat_id, chat_type, user_id."""

    def __init__(self, *, platform="telegram", chat_id="555", chat_type="dm",
                 user_id="555", is_bot=False, thread_id=None, profile=None):
        self.platform = platform
        self.chat_id = chat_id
        self.chat_type = chat_type
        self.user_id = user_id
        self.is_bot = is_bot
        self.thread_id = thread_id
        self.profile = profile


class FakeEvent:
    """Minimal MessageEvent (gateway/platforms/event.py:45)."""

    def __init__(self, text, source, message_id="42", *, platform_update_id=None,
                 media_types=None, media_urls=None):
        self.text = text
        self.source = source
        self.message_id = message_id
        self.platform_update_id = platform_update_id
        self.media_types = list(media_types or [])
        self.media_urls = list(media_urls or [])


class FakeDB:
    """SessionDB-like: title -> row, and a compression chain map."""

    def __init__(self, *, title="Bot Chat", session_id="root", tip=None, chain=None):
        self._title = title
        self._session_id = session_id
        self._tip = tip
        self._chain = chain or {}

    def get_session_by_title(self, title):
        if self._title is None or title != self._title:
            return None
        return {"id": self._session_id, "title": self._title}

    def get_compression_tip(self, session_id):
        if session_id in self._chain:
            return self._chain[session_id]
        return self._tip

    def close(self):
        pass


class RecordingSender:
    """Records ``send_fn(chat_id, text, silent)`` calls; returns a fake receipt."""

    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def __call__(self, chat_id, text, silent):
        self.calls.append({"chat_id": chat_id, "text": text, "silent": silent})
        if self.error:
            return {"error": self.error}
        return {"message_id": len(self.calls)}


def load_package():
    """Import ``__init__.py`` the way the Hermes loader does (``hermes_plugins.telegram_bridge``)."""
    import importlib.util
    import sys
    import types
    from pathlib import Path

    name = "hermes_plugins.telegram_bridge"
    if name in sys.modules:
        return sys.modules[name]
    bridge_dir = Path(__file__).resolve().parents[1]
    if "hermes_plugins" not in sys.modules:
        parent = types.ModuleType("hermes_plugins")
        parent.__path__ = []
        sys.modules["hermes_plugins"] = parent
    spec = importlib.util.spec_from_file_location(
        name, bridge_dir / "__init__.py", submodule_search_locations=[str(bridge_dir)]
    )
    module = importlib.util.module_from_spec(spec)
    module.__package__ = name
    module.__path__ = [str(bridge_dir)]
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module
