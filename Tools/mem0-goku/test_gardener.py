import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

spec = importlib.util.spec_from_file_location("gardener", Path(__file__).with_name("mem0_gardener.py"))
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)

NOW = datetime(2026, 10, 10, tzinfo=timezone.utc)


def row(i, text, days, agent="poke"):
    return {"id": f"id{i}-aaaaaaaa", "memory": text, "agent_id": agent,
            "created_at": (NOW - timedelta(days=days)).isoformat()}


def test_finds_exact_and_near_duplicates_but_not_unrelated():
    rows = [row(1, "User prefers dark mode.", 100), row(2, "user prefers dark mode", 5, "hermes"),
            row(3, "User prefers dark mode in the editor.", 3), row(4, "Flight to Berlin on Friday", 2)]
    pairs = g.find_duplicates(rows)
    ids = {(a["id"][:3], b["id"][:3]) for a, b, _ in pairs}
    assert ("id1", "id2") in ids
    assert all("id4" not in p for p in ids)


def test_stale_lists_old_rows_oldest_first_and_never_modifies_input():
    rows = [row(1, "a", 400), row(2, "b", 10), row(3, "c", 200)]
    stale = g.find_stale(rows, NOW, 180)
    assert [r["id"][:3] for r, _ in stale] == ["id1", "id3"]
    assert len(rows) == 3


def test_report_is_read_only_text_with_ids_and_short_snippets():
    rows = [row(1, "x" * 300, 400)]
    text = g.render(rows, [], g.find_stale(rows, NOW, 180), 180, NOW)
    assert "id1-aaaa" in text and "x" * 100 not in text and "nothing was deleted" in text
