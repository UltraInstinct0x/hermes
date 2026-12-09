from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from testkit import FakeMem0, make_provider


def _days_ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


ROWS = [
    {"id": "r1", "memory": "from poke", "score": 0.90, "agent_id": "poke", "user_id": "goku"},
    {"id": "r2", "memory": "from hermes", "score": 0.89, "agent_id": "hermes", "user_id": "goku"},
    {"id": "r3", "memory": "from clawd", "score": 0.50, "metadata": {"agent_id": "clawd"}, "user_id": "goku"},
]


def test_configured_principal_overrides_gateway_sender_id(plugin):
    provider = plugin.Mem0GokuMemoryProvider()
    with patch.object(plugin, "_load_config", return_value={
        "api_key": "test-key", "host": "https://mem0.example.invalid", "user_id": "goku", "agent_id": "poke",
    }):
        provider.initialize(session_id="telegram-session", platform="telegram", user_id="123456789")
    assert provider._user_id == "goku"
    assert provider._agent_id == "poke"


def test_config_reads_profile_scoped_secrets_and_mem0_json(plugin, monkeypatch, tmp_path):
    seen = []

    def fake_secret(name, default=None):
        seen.append(name)
        return {"MEM0_API_KEY": "from-scope", "MEM0_HOST": "https://scoped.example.invalid"}.get(name, default)

    monkeypatch.setattr(plugin, "get_secret", fake_secret)
    monkeypatch.setattr(plugin, "get_hermes_home", lambda: tmp_path)
    (tmp_path / "mem0.json").write_text('{"user_id": "goku", "agent_id": "scout", "base_url": "https://file.example.invalid"}')
    cfg = plugin._load_config()
    assert cfg["api_key"] == "from-scope"
    assert cfg["host"] == "https://file.example.invalid"  # mem0.json wins over the env default
    assert cfg["agent_id"] == "scout"
    assert {"MEM0_API_KEY", "MEM0_HOST"} <= set(seen)


def test_default_search_is_user_wide_and_own_memories_rank_first(plugin):
    server = FakeMem0(ROWS)
    provider = make_provider(plugin, server, agent_id="hermes")
    out = provider._search("anything")
    sent = server.calls("POST", "/search")[0]["json"]
    assert sent["filters"] == {"user_id": "goku"}
    assert "rerank" not in sent
    assert out[0]["memory"] == "from hermes"
    assert {r["memory"] for r in out} == {"from poke", "from hermes", "from clawd"}


def test_explicit_agent_id_scopes_the_search(plugin):
    server = FakeMem0(ROWS)
    provider = make_provider(plugin, server)
    provider._search("anything", agent_id="clawd")
    assert server.calls("POST", "/search")[0]["json"]["filters"] == {"user_id": "goku", "agent_id": "clawd"}


def test_writes_stay_tagged_with_own_agent_id(plugin):
    server = FakeMem0()
    provider = make_provider(plugin, server, agent_id="hermes")
    provider._add([{"role": "user", "content": "x"}], infer=False)
    body = server.calls("POST", "/memories")[0]["json"]
    assert body["agent_id"] == "hermes"
    assert body["user_id"] == "goku"


def test_recent_memory_outranks_equally_relevant_old_one_but_nothing_is_hidden(plugin):
    provider = make_provider(plugin, FakeMem0())
    rows = [
        {"memory": "old", "score": 0.80, "agent_id": "poke", "updated_at": _days_ago(400)},
        {"memory": "new", "score": 0.70, "agent_id": "poke", "updated_at": _days_ago(2)},
        {"memory": "undated", "score": 0.005, "agent_id": "poke"},
    ]
    out = provider._rerank_recent(rows, own_boost=False)
    assert [r["memory"] for r in out] == ["new", "old", "undated"]


def test_half_life_is_configurable_and_zero_disables_decay(plugin):
    provider = make_provider(plugin, FakeMem0())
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


def test_label_shows_absolute_recorded_date_and_writer(plugin):
    row = {"memory": "m", "agent_id": "clawd", "created_at": "2026-07-02T10:00:00+00:00"}
    assert plugin._labelled(row) == "[recorded 2026-07-02 · clawd] m"
    assert plugin._labelled({"memory": "m", "metadata": {"agent_id": "clawd"}}) == "[clawd] m"


def test_prefetch_block_is_bounded_and_labelled(plugin):
    rows = [{"memory": "m" * 900, "agent_id": "poke", "created_at": "2026-12-05T00:00:00Z"} for _ in range(10)]
    block = plugin._prefetch_block(rows)
    lines = block.split("\n")
    assert len(lines) <= plugin.PREFETCH_MAX_ITEMS
    assert len(block) <= plugin.PREFETCH_TOTAL_CHARS + 20
    assert lines[0].startswith("- [recorded 2026-12-05 · poke] ")
    assert plugin._prefetch_block([]) == ""
