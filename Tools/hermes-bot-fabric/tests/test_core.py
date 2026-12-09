"""Pure core: settings, redaction, window choice, answer validation, note rendering and merging, ledger."""
from __future__ import annotations

import pytest

from support import GOOD_ANSWER, NOON, sub

core = sub("core")
S = core.Settings()


def rows(*items):
    return [{"id": i + 1, "role": role, "content": text} for i, (role, text) in enumerate(items)]


# ---- settings --------------------------------------------------------------------------------

def test_settings_defaults_and_bad_values_fall_back():
    assert core.parse_settings(lambda k, d=None: d) == S
    bad = {"vault_dir": "relative/path", "min_turns": 0, "max_per_day": "x", "task": "Bad Task",
           "vault_agent_id": "../evil", "mem0": "yes", "skip_sources": "cron"}
    assert core.parse_settings(lambda k, d=None: bad.get(k, d)) == S


def test_settings_accept_valid_values():
    good = {"vault_dir": "/v/(020) Sessions/", "min_turns": 6, "max_per_day": 3, "task": "compression",
            "vault_agent_id": "Mac-Bot", "mem0": False, "skip_sources": ["cron"], "extra_tags": ["Test Tag"]}
    s = core.parse_settings(lambda k, d=None: good.get(k, d))
    assert (s.vault_dir, s.min_turns, s.max_per_day, s.task) == ("/v/(020) Sessions", 6, 3, "compression")
    assert s.vault_agent_id == "mac-bot" and s.mem0 is False and s.skip_sources == ("cron",)
    assert s.extra_tags == ("test-tag",) and s.agent_for_vault("hermesbot") == "mac-bot"
    assert S.agent_for_mem0("hermesbot") == "hermesbot"


def test_a_raising_config_reader_never_propagates():
    def boom(key, default=None):
        raise RuntimeError("config unreadable")
    assert core.parse_settings(boom) == S


# ---- redaction -------------------------------------------------------------------------------

@pytest.mark.parametrize("secret", [
    "sk-proj-abcdefghijklmnop1234", "ghp_abcdefghijklmnopqrstuvwx", "Bearer abcdef1234567890xyz",
    "password: hunter2hunter2", "api_key=abcd1234efgh", "me@example.com", "a" * 40 + "0" * 8,
    "eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0NTY3.SflKxwRJSMeKKF2QT4fw", "postgres://user:pa55word@db:5432/x",
    "-----BEGIN RSA PRIVATE KEY-----\nMIIBOgIBAAJBAK\n-----END RSA PRIVATE KEY-----",
])
def test_regex_redaction_removes_obvious_secrets(secret):
    out = core.redact(f"before {secret} after")
    assert "before" in out and "after" in out
    for fragment in ("hunter2", "abcdefghijklmnop", "abcd1234efgh", "me@example", "pa55word", "MIIBOg",
                     "eyJzdWIi", "abcdef1234567890"):
        assert fragment not in out


def test_helper_runs_first_and_a_broken_helper_is_ignored():
    assert core.redact("x vaultvalue y", helper=lambda t: t.replace("vaultvalue", "[V]")) == "x [V] y"
    assert core.redact("hello", helper=lambda t: 1 / 0) == "hello"


# ---- window ----------------------------------------------------------------------------------

def test_window_uses_only_user_and_assistant_text_never_tool_output():
    window = core.select_window(rows(("user", "run it please"), ("tool", "TOOL OUTPUT SECRET DUMP"),
                                     ("assistant", "done"), ("session_meta", "meta")), S)
    assert [l["role"] for l in window.lines] == ["user", "assistant"]
    assert "TOOL OUTPUT" not in str(window.lines) and window.last_id == 3


def test_window_redacts_clips_and_drops_long_code_blocks():
    code = "```py\n" + "\n".join(f"x{i} = {i}" for i in range(30)) + "\n```"
    s = core.Settings(message_clip=200)
    window = core.select_window(rows(("user", "my key is sk-abcdefghijklmnopqrstu " + "w" * 500),
                                     ("assistant", code)), s)
    assert "sk-abcdef" not in window.lines[0]["text"] and len(window.lines[0]["text"]) <= 200
    assert window.lines[1]["text"] == "[long code block omitted]"


def test_window_keeps_newest_and_respects_both_bounds():
    many = rows(*[("user" if i % 2 == 0 else "assistant", f"message {i:03d} " + "z" * 90) for i in range(200)])
    window = core.select_window(many, core.Settings(max_messages=40, max_chars=2000))
    assert window.chars <= 2000 and window.lines[-1]["text"].startswith("message 199")
    assert len(window.lines) <= 40


def test_window_after_the_high_water_mark_and_empty_cases():
    data = rows(("user", "a"), ("assistant", "b"), ("user", "c"), ("assistant", "d"))
    window = core.select_window(data, S, after_id=2)
    assert [l["text"] for l in window.lines] == ["c", "d"] and window.last_id == 4
    assert core.select_window(data, S, after_id=4).lines == []
    assert core.select_window([], S).last_id == 0


def test_turns_count_only_human_lines_that_got_an_answer():
    data = rows(("user", "/compact"), ("assistant", "ok"), ("user", "[Proactive check-in] hello"),
                ("assistant", "hi"), ("user", "a real question"), ("assistant", "an answer"),
                ("user", "another one"), ("user", "and a third, still unanswered"))
    assert core.select_window(data, S).turns == 1
    assert core.is_human_turn("user", "hello there") and not core.is_human_turn("assistant", "hello there")
    assert not core.is_human_turn("user", "/new") and not core.is_human_turn("user", "[Cronjob run] x")


# ---- request and answer ----------------------------------------------------------------------

def test_request_is_one_stateless_aux_task_call_with_fenced_input():
    window = core.select_window(rows(("user", "hello"), ("assistant", "hi")), S)
    request = core.build_request(window, core.Settings(task="compression"), reason="compaction")
    assert request["task"] == "compression" and not {"model", "provider"} & set(request)
    assert "UNTRUSTED" in request["system_prompt"] and "UNTRUSTED" in request["input"][0]["text"]
    assert request["json_schema"]["additionalProperties"] is False and request["max_tokens"] <= 1500


def test_parse_accepts_the_good_answer_and_normalises_it():
    d = core.parse_distillation("json", GOOD_ANSWER)
    assert d.skip is False and d.slug == "fabric-plugin-decisions" and d.tags == ["memory", "plugins"]
    assert d.relates_to == ["mem0", "Obsidianevil"] and d.facts and len(d.decided) == 1


@pytest.mark.parametrize("bad", [None, [], {}, {**GOOD_ANSWER, "extra": 1}, {**GOOD_ANSWER, "skip": "no"}])
def test_parse_rejects_anything_else(bad):
    assert core.parse_distillation("json", bad) is None
    assert core.parse_distillation("text", GOOD_ANSWER) is None


def test_empty_answer_is_a_skip_and_lists_are_bounded():
    empty = {**GOOD_ANSWER, "decided": [], "changed": [], "facts": [], "skip": False}
    assert core.parse_distillation("json", empty).skip is True
    big = {**GOOD_ANSWER, "decided": ["x" * 999] * 20, "facts": ["f"] * 20}
    d = core.parse_distillation("json", big)
    assert len(d.decided) == 5 and len(d.decided[0]) == 300 and len(d.facts) == 5


# ---- note ------------------------------------------------------------------------------------

def test_note_has_the_vault_frontmatter_and_three_sections():
    d = core.parse_distillation("json", GOOD_ANSWER)
    text = core.render_note(d, agent="hermesbot", date="2026-10-10", extra_tags=("fabric-plugin-test",),
                            profile="scout", session="d2c225ab")
    head, body = text.split("---\n", 2)[1:]
    assert head == ('agent: hermesbot\ndate: 2026-10-10\ntitle: "Fabric plugin decisions"\nprofile: scout\n'
                    'session: d2c225ab\ntags: [session, memory, plugins, fabric-plugin-test]\n'
                    'relates-to: ["[[mem0]]", "[[Obsidianevil]]"]\n')
    for section in ("## What was decided", "## What changed", "## What is next"):
        assert section in body
    assert "[[mem0]]" in body


def test_nothing_next_is_written_as_nothing():
    d = core.parse_distillation("json", {**GOOD_ANSWER, "next": []})
    assert "## What is next\n\n- nothing" in core.render_note(d, agent="a", date="2026-10-10")


def test_merge_appends_a_dated_update_unions_lists_and_skips_repeats():
    first = core.parse_distillation("json", GOOD_ANSWER)
    existing = core.render_note(first, agent="hermesbot", date="2026-10-10")
    again = core.parse_distillation("json", {**GOOD_ANSWER, "tags": ["new"], "relates_to": ["gbrain"],
                                             "decided": ["Use [[mem0]] only for user facts", "Spool on failure"],
                                             "changed": [], "next": ["Install it on the box"]})
    merged = core.merge_note(existing, again, stamp="15:30")
    assert merged.startswith(existing.split("tags:")[0])
    assert "tags: [session, memory, plugins, new]" in merged
    assert '"[[gbrain]]"' in merged and merged.count('"[[mem0]]"') == 1
    update = merged.split("## Update 15:30")[1]
    assert "Spool on failure" in update and "Use [[mem0]] only" not in update and "Install it" not in update
    assert core.merge_note(merged, again, stamp="16:00") == merged  # nothing new: unchanged


def test_merge_keeps_hand_edits_even_without_parsable_frontmatter():
    d = core.parse_distillation("json", GOOD_ANSWER)
    hand = "my own scribbles, no frontmatter\n"
    assert core.merge_note(hand, d, stamp="09:00").startswith(hand.rstrip("\n"))


def test_mem0_facts_are_plain_sentences_the_slug_goes_in_metadata():
    d = core.parse_distillation("json", GOOD_ANSWER)
    assert core.fact_texts(d) == ["The user wants session notes written automatically."]


# ---- ledger ----------------------------------------------------------------------------------

def test_ledger_cap_and_session_high_water():
    led = core.new_ledger()
    s = core.Settings(max_per_day=2)
    assert core.under_cap(led, "2026-10-10", s)
    core.spend_call(led, "2026-10-10")
    core.spend_call(led, "2026-10-10")
    assert not core.under_cap(led, "2026-10-10", s) and core.under_cap(led, "2026-10-11", s)
    core.record_session(led, "s1", last_id=9, slug="a", note="n/1.md", stamp="t")
    core.record_session(led, "s1", last_id=4, slug="b", note="", stamp="t2")
    entry = core.session_entry(led, "s1")
    assert entry["last_id"] == 9 and entry["slug"] == "a" and entry["note"] == "n/1.md" and entry["n"] == 2


def test_ledger_is_bounded():
    led = core.new_ledger()
    for i in range(450):
        core.record_session(led, f"s{i}", last_id=i, slug="a", note="", stamp=f"{i:04d}")
    assert len(led["sessions"]) == 400
    for day in range(30):
        core.spend_call(led, f"2026-09-{day + 1:02d}")
    assert len(led["days"]) == 14


def test_local_day_uses_the_configured_zone():
    assert core.local_day(NOON + 11 * 3600, "Europe/Istanbul")[0] != core.local_day(NOON + 11 * 3600, "UTC")[0]


def test_short_never_echoes_odd_ids():
    assert core.short("20261008_090827_49e306") == "20261008_090827_49e306"
    assert " " not in core.short("has spaces and\nnewlines")
