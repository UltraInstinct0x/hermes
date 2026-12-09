"""Write discipline done by code: size cap, update an existing note on the same topic instead of creating a
duplicate (same slug on another day, then a gbrain hit), refresh a known mem0 fact instead of adding it
again, and the session-end-only switch for the voice profile."""
from __future__ import annotations

from support import GOOD_ANSWER, FakeGbrain, FakeMem0, conversation, sub

core, adapters = sub("core"), sub("adapters")


def notes(world):
    return sorted(world.vault.rglob("*.md"))


def distil(world, sid="s1", reason="finalize"):
    return world.fabric().distill(sid, reason)


# ---- pure helpers ------------------------------------------------------------------------------

def test_a_long_distillation_is_trimmed_to_the_note_cap():
    big = {**GOOD_ANSWER, **{k: ["word " * 59 + str(i) for i in range(5)] for k in ("decided", "changed", "next")}}
    d = core.parse_distillation("json", big)
    text = core.render_note(d, agent="hermesbot", date="2026-10-17", profile="hermesbot", session="abcd1234")
    assert len(text) <= core.NOTE_MAX_CHARS and text.startswith("---\nagent: hermesbot\n")
    assert "session: abcd1234" in text and "## What was decided" in text


def test_a_merge_block_is_capped_and_dated_with_the_session():
    d = core.parse_distillation("json", {**GOOD_ANSWER, "decided": ["x" * 290 + str(i) for i in range(5)],
                                         "changed": ["y" * 290 + str(i) for i in range(5)]})
    merged = core.merge_note("---\nagent: a\ntags: [session]\nrelates-to: []\n---\n\n# t\n", d,
                             stamp="2026-10-17 10:00", session="abcd1234")
    block = merged.split("## Update", 1)[1]
    assert "2026-10-17 10:00 (session abcd1234)" in block and len(block) <= core.NOTE_MAX_CHARS


def test_session_ref_is_eight_safe_characters():
    assert core.session_ref("20261006_141128_d2c225") == "8_d2c225"
    assert core.session_ref("") == "unknown" and core.session_ref("a/b") == "ab"


def test_note_with_slug_picks_the_newest_dated_match_only():
    names = ["2026-10-10-tts-barge-in-testi.md", "2026-10-15-tts-barge-in-testi.md",
             "2026-10-16-tts-barge-in-testi-2.md", "notes-tts-barge-in-testi.md"]
    assert core.note_with_slug(names, "tts-barge-in-testi") == "2026-10-15-tts-barge-in-testi.md"
    assert core.note_with_slug(names, "other") is None


def test_note_from_gbrain_keeps_only_this_agents_session_notes_above_the_score():
    out = ("UPGRADE_AVAILABLE x\n[0.9500] 015-agents/skills/shared/x/skill -- body\n"
           "[0.9000] 020-sessions/poke/2026-10-01-plan -- other agent\n"
           "[0.7000] 020-sessions/hermesbot/2026-10-02-low -- too low\n"
           "[0.8874] 020-sessions/hermesbot/2026-10-11-14-gun-beslenme-plani -- # Session\n")
    names = ["2026-10-02-low.md", "2026-10-11-14-gun-beslenme-plani.md"]
    assert core.note_from_gbrain(out, names, "hermesbot", 80) == "2026-10-11-14-gun-beslenme-plani.md"
    assert core.note_from_gbrain(out, names, "hermesbot", 95) is None
    assert core.note_from_gbrain(out, [], "hermesbot", 50) is None  # indexed but no file: create


def test_same_fact_and_confirmed_marker():
    assert core.same_fact("The user wants session notes written automatically.",
                          "the user wants session notes written automatically [confirmed 2026-10-01]")
    assert not core.same_fact("The user likes tea.", "The user dislikes cooking and prefers cycling.")
    once = core.confirmed("Fact.", "2026-10-01")
    assert core.confirmed(once, "2026-10-17") == "Fact. [confirmed 2026-10-17]"


def test_new_switches_parse_with_bounds():
    s = core.parse_settings({"on_compaction": False, "concept_min_score": 30, "fact_dedup": "no"}.get)
    assert s.on_compaction is False and s.concept_min_score == 80 and s.fact_dedup is True


# ---- runtime -----------------------------------------------------------------------------------

def test_same_topic_on_a_later_day_updates_the_earlier_note(world):
    old = world.vault / "hermesbot" / "2026-10-10-fabric-plugin-decisions.md"
    old.parent.mkdir()
    old.write_text("---\nagent: hermesbot\ntags: [session]\nrelates-to: []\n---\n\n# Earlier\n\nhand edit\n")
    world.make_db([("s1", "desktop")], conversation(5))
    out = distil(world)
    assert out["status"] == "done" and out["note"] == "hermesbot/2026-10-10-fabric-plugin-decisions.md"
    assert notes(world) == [old]
    text = old.read_text()
    assert "hand edit" in text and "## Update 2026-10-13" in text and world.gbrain.queries == []


def test_a_gbrain_hit_on_another_slug_is_updated_instead_of_a_new_note(world):
    hit = world.vault / "hermesbot" / "2026-10-11-memory-plugin-plan.md"
    hit.parent.mkdir()
    hit.write_text("---\nagent: hermesbot\ntags: [session]\nrelates-to: []\n---\n\n# Plan\n")
    world.gbrain.output = "[0.9100] 020-sessions/hermesbot/2026-10-11-memory-plugin-plan -- # Plan\n"
    world.make_db([("s1", "desktop")], conversation(5))
    out = distil(world)
    assert out["note"] == "hermesbot/2026-10-11-memory-plugin-plan.md" and notes(world) == [hit]
    assert world.gbrain.queries == ["Fabric plugin decisions"]
    assert '"matched": "gbrain"' in (world.home / "fabric" / "decisions.log").read_text()


def test_gbrain_failure_falls_back_to_creating_quietly(world):
    world.gbrain.error = RuntimeError("gbrain exit 1")
    world.make_db([("s1", "desktop")], conversation(5))
    out = distil(world)
    assert out["status"] == "done" and len(notes(world)) == 1
    assert "gbrain_failed" in (world.home / "fabric" / "decisions.log").read_text()


def test_the_session_keeps_writing_to_its_known_note_across_days(world):
    world.make_db([("s1", "desktop")], conversation(5))
    first = distil(world)
    import sqlite3
    conn = sqlite3.connect(world.home / "state.db")
    for _sid, role, content in conversation(5):
        conn.execute("INSERT INTO messages (session_id, role, content, timestamp) VALUES ('s1', ?, ?, 0)",
                     (role, content + " later"))
    conn.commit()
    conn.close()
    world.clock.t += 2 * 86400
    world.llm.answer = {**GOOD_ANSWER, "decided": ["A later decision"]}
    second = distil(world)
    assert second["note"] == first["note"] and len(notes(world)) == 1
    assert "A later decision" in notes(world)[0].read_text()


def test_a_known_fact_is_refreshed_not_duplicated(world):
    world.make_db([("a", "desktop"), ("b", "desktop")], conversation(5, "a") + conversation(5, "b"))
    distil(world, "a")
    world.llm.answer = {**GOOD_ANSWER, "slug": "other-topic",
                        "facts": ["The user wants session notes written automatically.", "The user drinks tea."]}
    distil(world, "b")
    assert [facts for facts, _ in world.mem0.added] == [
        ["The user wants session notes written automatically."], ["The user drinks tea."]]
    assert world.mem0.updates == [("m0", "The user wants session notes written automatically. [confirmed 2026-10-13]")]


def test_on_compaction_false_ignores_the_compaction_signal(world):
    world.ctx.settings["on_compaction"] = False
    world.make_db([("s1", "desktop")], conversation(5))
    fabric = world.fabric()
    fabric.on_aux_call(aux_task="compression", session_id="s1", retry_count=0, api_request_id="r1")
    assert fabric.spool.items() == []
    fabric.on_finalize(session_id="s1")
    assert [item["reason"] for _n, item in fabric.spool.items()] == ["finalize"]


def test_mem0_update_failure_keeps_the_delivery_pending(world):
    world.make_db([("a", "desktop"), ("b", "desktop")], conversation(5, "a") + conversation(5, "b"))
    distil(world, "a")
    world.mem0.fail = True
    world.llm.answer = {**GOOD_ANSWER, "slug": "other-topic"}
    assert distil(world, "b")["status"] == "spooled"


def test_gbrain_adapter_runs_the_cli_and_raises_on_failure():
    class Done:
        def __init__(self, code, out):
            self.returncode, self.stdout = code, out
    calls = []
    ok = adapters.GbrainSearch(runner=lambda argv, **kw: calls.append(argv) or Done(0, "[0.9] x -- y\n"))
    assert ok.search("topic") == "[0.9] x -- y\n" and calls == [["gbrain", "search", "topic", "--limit", "20"]]
    bad = adapters.GbrainSearch(runner=lambda argv, **kw: Done(2, ""))
    try:
        bad.search("topic")
        raised = False
    except RuntimeError:
        raised = True
    assert raised


def test_mem0_client_update_is_a_put_on_the_memory():
    seen = []

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"message": "ok"}'

    def opener(request, timeout):
        seen.append((request.get_method(), request.full_url, request.data))
        return Resp()
    client = adapters.Mem0Client({"api_key": "k", "host": "https://m.example", "user_id": "u"},
                                 agent_id="canary", opener=opener)
    client.update("id/1", "text [confirmed 2026-10-17]")
    assert seen == [("PUT", "https://m.example/memories/id%2F1", b'{"text": "text [confirmed 2026-10-17]"}')]


def test_fake_mem0_is_used_unchanged_by_other_tests():
    assert FakeMem0().search("x") == [] and FakeGbrain().search("x") == ""
