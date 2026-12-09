"""Import the plugin the way the Hermes loader does, with no Hermes installed, plus fakes.

Fakes over mocks: a real sqlite state.db built in tmp_path, a real vault directory, a fake model
that returns a canned structured answer, a fake mem0 client, a fixed clock. No network.
"""
from __future__ import annotations

import importlib
import importlib.util
import sqlite3
import sys
import types
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1]
PKG_NAME = "hermes_plugins.hermes_bot_fabric"

# 2026-10-13 12:00 UTC
NOON = 1791892800.0


def load_plugin():
    if PKG_NAME in sys.modules:
        return sys.modules[PKG_NAME]
    if "hermes_plugins" not in sys.modules:
        parent = types.ModuleType("hermes_plugins")
        parent.__path__ = []  # type: ignore[attr-defined]
        sys.modules["hermes_plugins"] = parent
    spec = importlib.util.spec_from_file_location(
        PKG_NAME, PLUGIN_DIR / "__init__.py", submodule_search_locations=[str(PLUGIN_DIR)])
    module = importlib.util.module_from_spec(spec)
    module.__package__ = PKG_NAME
    module.__path__ = [str(PLUGIN_DIR)]  # type: ignore[attr-defined]
    sys.modules[PKG_NAME] = module
    spec.loader.exec_module(module)
    return module


def sub(name: str):
    load_plugin()
    return importlib.import_module(f"{PKG_NAME}.{name}")


class Clock:
    def __init__(self, t: float = NOON):
        self.t = t

    def __call__(self) -> float:
        return self.t


class FakeUsage:
    total_tokens = 777


class FakeResult:
    def __init__(self, parsed, content_type="json"):
        self.parsed, self.content_type, self.model, self.usage = parsed, content_type, "fake-aux-model", FakeUsage()


GOOD_ANSWER = {
    "skip": False, "title": "Fabric plugin decisions", "slug": "Fabric Plugin Decisions!",
    "tags": ["Memory", "plugins"], "relates_to": ["[[mem0]]", "Obsidian|evil"],
    "decided": ["Use [[mem0]] only for user facts"], "changed": ["Added the fabric plugin"],
    "next": ["Install it on the box"], "facts": ["The user wants session notes written automatically."],
}


class FakeLlm:
    def __init__(self, answer=None, error: Exception | None = None):
        self.answer, self.error, self.requests = dict(GOOD_ANSWER) if answer is None else answer, error, []

    def complete_structured(self, **kw):
        self.requests.append(kw)
        if self.error:
            raise self.error
        return FakeResult(self.answer)


class FakeCtx:
    """Just enough of PluginContext: settings, hooks, CLI, and the model facade."""

    def __init__(self, settings: dict | None = None, llm=None):
        self.settings, self.llm = settings or {}, llm
        self.hooks, self.cli = {}, {}

    def get_config(self, key, default=None):
        return self.settings.get(key, default)

    def register_hook(self, name, callback):
        self.hooks.setdefault(name, []).append(callback)

    def register_cli_command(self, name, help, setup_fn, handler_fn=None, **kw):
        self.cli[name] = (setup_fn, handler_fn)


class FakeMem0:
    def __init__(self, fail: bool = False, infer_error: Exception | None = None):
        self.fail, self.added, self.ready, self.infer_error, self.infers = fail, [], True, infer_error, []

    def add(self, facts, *, metadata, infer=False):
        if self.fail:
            raise RuntimeError("mem0 down")
        if infer and self.infer_error:
            raise self.infer_error
        self.infers.append(infer)
        self.added.append((list(facts), dict(metadata)))

    def list_all(self):
        return [{"id": f"m{i}", "memory": f, "metadata": md} for i, (facts, md) in enumerate(self.added) for f in facts]

    def search(self, query, top_k=5):
        rows = [{"id": f"m{i}", "memory": self.texts.get(f"m{i}", f), "metadata": md}
                for i, (f, md) in enumerate((f, md) for facts, md in self.added for f in facts)]
        return rows[:top_k]

    @property
    def texts(self) -> dict:
        return self.__dict__.setdefault("_texts", {})

    def update(self, memory_id, text):
        if self.fail:
            raise RuntimeError("mem0 down")
        self.texts[memory_id] = text
        self.__dict__.setdefault("updates", []).append((memory_id, text))


class FakeGbrain:
    """`gbrain search` stand-in: canned stdout, records queries; `error` makes it raise."""

    def __init__(self, output: str = "", error: Exception | None = None):
        self.output, self.error, self.queries = output, error, []

    def search(self, query, limit=20):
        self.queries.append(query)
        if self.error:
            raise self.error
        return self.output


def make_db(home: Path, sessions: list, messages: list) -> None:
    """sessions: [(id, source)], messages: [(session_id, role, content)] in insertion order."""
    conn = sqlite3.connect(home / "state.db")
    conn.executescript(
        "CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT NOT NULL, message_count INTEGER DEFAULT 0);"
        "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, role TEXT NOT NULL,"
        " content TEXT, timestamp REAL NOT NULL DEFAULT 0, _compressed_summary INTEGER NOT NULL DEFAULT 0);")
    conn.executemany("INSERT INTO sessions (id, source) VALUES (?, ?)", sessions)
    for row in messages:
        sid, role, content, *rest = row
        conn.execute("INSERT INTO messages (session_id, role, content, timestamp, _compressed_summary) "
                     "VALUES (?, ?, ?, ?, ?)", (sid, role, content, rest[0] if rest else NOON,
                                                rest[1] if len(rest) > 1 else 0))
    conn.commit()
    conn.close()


def conversation(turns: int, sid: str = "s1") -> list:
    rows = []
    for i in range(turns):
        rows.append((sid, "user", f"question number {i} about the fabric plugin design"))
        rows.append((sid, "assistant", f"answer number {i} with some detail"))
    return rows
