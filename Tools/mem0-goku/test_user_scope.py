import importlib.util
import sys
from pathlib import Path
from unittest.mock import patch


PLUGIN_PATH = Path(__file__).with_name("__init__.py")


def load_plugin():
    spec = importlib.util.spec_from_file_location("mem0_goku_under_test", PLUGIN_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_configured_principal_overrides_gateway_sender_id():
    module = load_plugin()
    provider = module.Mem0GokuMemoryProvider()

    with patch.object(
        module,
        "_load_config",
        return_value={
            "api_key": "test-key",
            "host": "https://mem0.example.invalid",
            "user_id": "goku",
            "agent_id": "poke",
            "rerank": True,
        },
    ):
        provider.initialize(
            session_id="telegram-session",
            platform="telegram",
            user_id="123456789",
        )

    assert provider._user_id == "goku"
    assert provider._agent_id == "poke"


def _provider(module):
    provider = module.Mem0GokuMemoryProvider()
    with patch.object(
        module,
        "_load_config",
        return_value={"api_key": "k", "host": "https://example.invalid", "user_id": "goku", "agent_id": "hermes"},
    ):
        provider.initialize(session_id="s", platform="cli")
    return provider


class _FakeResp:
    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self._data


class _FakeClient:
    def __init__(self, rows):
        self.rows = rows
        self.posts = []
        self.gets = []

    def post(self, url, json=None):
        self.posts.append((url, json))
        return _FakeResp({"results": self.rows})

    def get(self, url, params=None):
        self.gets.append((url, params))
        return _FakeResp(self.rows)


ROWS = [
    {"memory": "from poke", "score": 0.90, "agent_id": "poke"},
    {"memory": "from hermes", "score": 0.89, "agent_id": "hermes"},
    {"memory": "from clawd", "score": 0.50, "metadata": {"agent_id": "clawd"}},
]


def test_default_search_is_user_wide_and_own_memories_rank_first():
    module = load_plugin()
    provider = _provider(module)
    client = _FakeClient(ROWS)
    with patch.object(provider, "_http_client", return_value=client):
        out = provider._search("anything")
    assert client.posts[0][1]["filters"] == {"user_id": "goku"}
    assert out[0]["memory"] == "from hermes"
    assert {r["memory"] for r in out} == {"from poke", "from hermes", "from clawd"}


def test_explicit_agent_id_scopes_the_search():
    module = load_plugin()
    provider = _provider(module)
    client = _FakeClient(ROWS)
    with patch.object(provider, "_http_client", return_value=client):
        provider._search("anything", agent_id="clawd")
    assert client.posts[0][1]["filters"] == {"user_id": "goku", "agent_id": "clawd"}


def test_writes_stay_tagged_with_own_agent_id():
    module = load_plugin()
    provider = _provider(module)
    client = _FakeClient([])
    with patch.object(provider, "_http_client", return_value=client):
        provider._add([{"role": "user", "content": "x"}], infer=False)
    assert client.posts[0][1]["agent_id"] == "hermes"
    assert client.posts[0][1]["user_id"] == "goku"


def test_profile_lists_all_agents_and_labels_them():
    module = load_plugin()
    provider = _provider(module)
    client = _FakeClient(ROWS)
    with patch.object(provider, "_http_client", return_value=client):
        assert provider._get_all()
        assert client.gets[0][1] == {"user_id": "goku"}
        assert provider._get_all("poke")
        assert client.gets[1][1] == {"user_id": "goku", "agent_id": "poke"}
    assert module._labelled(ROWS[2]) == "[clawd] from clawd"


def _days_ago(days):
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def test_recent_memory_outranks_equally_relevant_old_one_but_nothing_is_hidden():
    module = load_plugin()
    provider = _provider(module)
    rows = [
        {"memory": "old", "score": 0.80, "agent_id": "poke", "updated_at": _days_ago(400)},
        {"memory": "new", "score": 0.70, "agent_id": "poke", "updated_at": _days_ago(2)},
        {"memory": "undated", "score": 0.005, "agent_id": "poke"},
    ]
    out = provider._rerank_recent(rows, own_boost=False)
    assert [r["memory"] for r in out] == ["new", "old", "undated"]
    assert len(out) == 3


def test_half_life_is_configurable_and_zero_disables_decay():
    module = load_plugin()
    provider = _provider(module)
    rows = [
        {"memory": "old", "score": 0.80, "agent_id": "poke", "updated_at": _days_ago(400)},
        {"memory": "new", "score": 0.70, "agent_id": "poke", "updated_at": _days_ago(2)},
    ]
    provider._config = {"half_life_days": 0}
    assert [r["memory"] for r in provider._rerank_recent(rows, own_boost=False)] == ["old", "new"]
    provider._config = {"half_life_days": "30"}
    assert provider._half_life_days() == 30.0
    provider._config = {}
    assert provider._half_life_days() == 90.0


def test_label_shows_writer_and_age():
    module = load_plugin()
    row = {"memory": "m", "agent_id": "clawd", "created_at": _days_ago(120)}
    assert module._labelled(row) == "[clawd, 4mo] m"
    assert module._labelled({"memory": "m", "agent_id": "poke", "created_at": _days_ago(0.2)}) == "[poke, today] m"


def test_prefetch_block_is_bounded_and_labelled():
    module = load_plugin()
    rows = [{"memory": "m" * 900, "agent_id": "poke", "created_at": _days_ago(5)} for _ in range(10)]
    block = module._prefetch_block(rows)
    lines = block.split("\n")
    assert len(lines) <= module.PREFETCH_MAX_ITEMS
    assert len(block) <= module.PREFETCH_TOTAL_CHARS + 20
    assert lines[0].startswith("- [poke, 5d] ")
    assert module._prefetch_block([]) == ""
