"""Open issues: the ledger, routine results as signals, the issue wake, and the explanation line."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from support import HOUR, NOON, TZ, sub
from test_runtime import env  # noqa: F401  (fixture)


@pytest.fixture
def il():
    return sub("issues")


# ---- the ledger -----------------------------------------------------------------------------


def test_opening_is_quiet_updates_and_resolutions_are_news(il):
    issues = {}
    assert il.upsert(issues, "invoice-1042", now=1, title="Invoice 1042 unpaid", detail="Due Friday") == "opened"
    assert il.untold(issues) == []
    assert il.upsert(issues, "invoice-1042", now=2, detail="Due Friday") == "unchanged"
    assert il.upsert(issues, "invoice-1042", now=3, detail="Reminder sent") == "changed"
    assert [k for k, _ in il.untold(issues)] == ["invoice-1042"]
    assert il.mark_told(issues, [["invoice-1042", 2]]) == 1 and il.untold(issues) == []
    assert il.upsert(issues, "invoice-1042", now=4, detail="Paid", status="resolved") == "resolved"
    issue = issues["invoice-1042"]
    assert (issue["status"], issue["rev"], issue["told_rev"], issue["closed_at"]) == ("resolved", 3, 2, 4)
    assert il.change_line(issue) == "Invoice 1042 unpaid: resolved. Paid"


def test_announce_overrides_both_defaults(il):
    issues = {}
    il.upsert(issues, "a", now=1, title="A", announce=True)
    assert len(il.untold(issues)) == 1
    il.mark_told(issues, [["a", 1]])
    il.upsert(issues, "a", now=2, detail="new", announce=False)
    assert il.untold(issues) == []


def test_a_change_after_the_wake_was_claimed_stays_untold(il):
    issues = {}
    il.upsert(issues, "a", now=1, title="A")
    il.upsert(issues, "a", now=2, detail="x")              # rev 2, claimed by a wake
    il.upsert(issues, "a", now=3, detail="y")              # rev 3 lands while the bot talks
    il.mark_told(issues, [["a", 2]])
    assert [k for k, _ in il.untold(issues)] == ["a"]


def test_resolving_something_never_opened_is_not_news(il):
    issues = {}
    assert il.upsert(issues, "ghost", now=1, title="G", status="resolved") == "unchanged"
    assert issues == {}


@pytest.mark.parametrize("bad", [
    {"issue_id": "Has Space"}, {"issue_id": ""}, {"issue_id": "x" * 81},
    {"title": ""}, {"title": 5}, {"status": "maybe"}, {"source": "<script>"},
])
def test_bad_writes_are_refused(il, bad):
    args = {"issue_id": "ok-1", "title": "T", "status": "open", **bad}
    with pytest.raises(ValueError):
        il.upsert({}, args.pop("issue_id"), now=1, **args)


def test_text_is_one_printable_line_and_clipped(il):
    issues = {}
    il.upsert(issues, "a", now=1, title="Line\nbreak\x00and\x1b[31m colour", detail="d" * 2000)
    assert issues["a"]["title"] == "Line break and [31m colour"
    assert len(issues["a"]["detail"]) == il.DETAIL_MAX


def test_the_ledger_is_bounded_and_evicts_only_told_resolved_issues(il):
    issues = {}
    for n in range(il.MAX_ISSUES):
        il.upsert(issues, f"i{n}", now=n, title="T")
    with pytest.raises(ValueError, match="too many"):
        il.upsert(issues, "one-more", now=100, title="T")
    il.upsert(issues, "i0", now=101, status="resolved", announce=False)
    assert il.upsert(issues, "one-more", now=102, title="T") == "opened" and "i0" not in issues


def test_told_resolved_issues_are_forgotten_after_a_week(il):
    issues = {}
    il.upsert(issues, "a", now=0, title="A")
    il.upsert(issues, "a", now=1, status="resolved", announce=False)
    assert il.prune(issues, 1 + 6 * 24 * HOUR) == 0
    assert il.prune(issues, 1 + 8 * 24 * HOUR) == 1 and issues == {}


def test_a_corrupt_ledger_loads_as_what_is_still_valid(il):
    raw = {"good": {"title": "T", "detail": "", "status": "open", "rev": 1, "told_rev": 1,
                    "opened_at": 1, "updated_at": 1, "closed_at": 0},
           "Bad Id": {"title": "T", "status": "open", "rev": 1, "told_rev": 1},
           "no-rev": {"title": "T", "status": "open"}, "not-a-dict": 3}
    assert list(il.clean(raw)) == ["good"]
    core = sub("core")
    assert list(core.State.from_dict({"issues": raw}).issues) == ["good"]
    assert core.State.from_dict({"issues": "garbage"}).issues == {}


# ---- routines as signals ------------------------------------------------------------------------


def routine(job_id="1550faab73d6", name="Good morning", failing=False, status="ok",
            ran_at="2026-10-13T06:00:44+03:00", text=""):
    return {"id": job_id, "name": name, "failing": failing, "status": status, "ran_at": ran_at,
            "ran_ts": 0.0, "text": text, "enabled": True}


def test_a_failing_routine_opens_quietly_and_working_again_is_announced(il):
    issues = {}
    assert il.sync_routines(issues, [routine(failing=True, status="error")], 1) == [("cron:1550faab73d6", "opened")]
    assert il.untold(issues) == []
    # failing again with the same status does not churn
    assert il.sync_routines(issues, [routine(failing=True, status="error")], 2) == []
    assert il.sync_routines(issues, [routine()], 3) == [("cron:1550faab73d6", "resolved")]
    (issue_id, issue), = il.untold(issues)
    assert issue["title"] == 'Routine "Good morning" works again'
    assert "06:00" in issue["detail"]
    # a healthy routine with no open issue is not news
    assert il.sync_routines({}, [routine()], 4) == []


def test_routine_results_are_read_from_the_newest_output_file(tmp_path):
    src = sub("sources")
    out = tmp_path / "cron" / "output" / "6cc4949ac816"
    out.mkdir(parents=True)
    (out / "2026-10-12_06-01-13.md").write_text("# Cron Job\n## Response\nold")
    (out / "2026-10-13_06-00-42.md").write_text("# Cron Job\n\n## Prompt\nsecret prompt\n\n## Response\n\nFork is 3 commits behind.\n")
    (out / "notes.txt").write_text("ignored")
    (tmp_path / "cron" / "jobs.json").write_text(json.dumps({"jobs": [
        {"id": "6cc4949ac816", "name": "Hermes fork sync", "enabled": True, "schedule": "0 6 * * *",
         "last_status": "error", "failure_streak": 2, "last_run_at": "2026-10-13T06:00:44+03:00"},
        {"id": "../escape", "name": "bad id"}]}))
    collected = src.collect(tmp_path)
    (only,) = collected["routines"]
    assert only["text"] == "Fork is 3 commits behind." and only["failing"] is True
    assert only["ran_ts"] > 0 and "secret prompt" not in only["text"]
    assert collected["digests"] == {}                       # jobs.json is still never a digest


def test_a_symlinked_output_folder_is_not_read(tmp_path):
    src = sub("sources")
    real = tmp_path / "elsewhere"
    real.mkdir()
    (real / "2026-10-13_06-00-42.md").write_text("## Response\nnope")
    (tmp_path / "cron" / "output").mkdir(parents=True)
    (tmp_path / "cron" / "output" / "abcd1234").symlink_to(real)
    assert src.latest_output(tmp_path, "abcd1234") == ""


# ---- the decision ------------------------------------------------------------------------------


def decide_setup(core, **issue):
    policy = core.Policy(enabled=True, timezone=TZ)
    state = core.State(bound=True, bound_at=NOON - 20 * HOUR, last_nudge_ts=NOON - 10 * 60, nudges=3)
    sub("issues").upsert(state.issues, "a", now=NOON - 600, title="A")
    sub("issues").upsert(state.issues, "a", now=NOON - 300, detail="it moved")
    activity = core.Activity(last_activity_ts=NOON - 10 * 60, last_human_ts=NOON - 5 * HOUR)
    return policy, state, activity


def test_an_issue_change_wakes_without_waiting_for_the_idle_timer():
    core = sub("core")
    policy, state, activity = decide_setup(core)
    decision = core.decide(policy, state, activity, NOON)
    assert (decision.action, decision.reason, decision.issues) == ("wake", "issue_changed", (("a", 2),))


def test_an_issue_change_still_respects_busy_debounce_and_quiet_hours():
    core = sub("core")
    policy, state, activity = decide_setup(core)
    busy = core.Activity(last_activity_ts=NOON - 30, last_human_ts=NOON - 30, busy=True, busy_ts=NOON - 30)
    assert core.decide(policy, state, busy, NOON).reason == "busy"
    recent = core.Activity(last_activity_ts=NOON - 30, last_human_ts=NOON - 30)
    assert core.decide(policy, state, recent, NOON).reason == "debounce"
    night = NOON + 12 * HOUR                                 # 00:00 in Istanbul
    assert core.decide(policy, state, activity, night).reason == "quiet_hours"


def test_issue_wakes_are_spaced_and_capped_per_day():
    core = sub("core")
    policy, state, activity = decide_setup(core)
    state.issue_wakes = [NOON - 600]
    assert core.decide(policy, state, activity, NOON).reason == "issue_gap"
    state.issue_wakes = [NOON - 3 * HOUR + k for k in range(core.ISSUE_WAKES_PER_DAY)]
    assert core.decide(policy, state, activity, NOON).reason == "issue_budget"


def test_an_issue_wake_spends_no_idle_budget_and_is_no_unanswered_nudge():
    core = sub("core")
    policy, state, activity = decide_setup(core)
    decision = core.decide(policy, state, activity, NOON)
    core.begin_wake(state, decision, NOON, "fake", "w" * 32)
    assert state.wakes == [] and state.issue_wakes == [NOON] and state.nudges == decision.nudges
    assert state.last_wake["issues"] == [["a", 2]]


def test_the_issue_prompt_carries_the_change_and_forbids_silence():
    core = sub("core")
    policy, state, _ = decide_setup(core)
    prompt = core.build_issue_prompt(policy, NOON, [state.issues["a"]])
    assert prompt.startswith(core.MARKER)
    assert '"A: still open. it moved"' in prompt and "Do not reply [SILENT]" in prompt


def test_the_idle_prompt_names_concrete_threads():
    core = sub("core")
    policy = core.Policy(enabled=True, timezone=TZ)
    decision = core.Decision("wake", "due", elapsed_seconds=3 * HOUR)
    prompt = core.build_wake_prompt(policy, decision, NOON, followups=['Invoice "1042" unpaid'])
    assert "Invoice '1042' unpaid" in prompt and "only if every thread above is already handled" in prompt


def test_explain_is_one_calm_sentence_without_em_dashes():
    core = sub("core")
    policy, state, activity = decide_setup(core)
    text = core.explain(policy, state, activity, NOON)
    assert text == "1 open item(s) changed; the bot is about to tell you."
    state.issue_wakes = [NOON - 600]
    text = core.explain(policy, state, activity, NOON)
    assert "next one can go at 2026-10-13 12:20" in text and "1 update(s)" in text
    state.last_skip, state.last_result = {"ts": NOON - HOUR, "reason": "not_worth_waking"}, "skipped"
    assert "stayed quiet because a quick review found nothing specific to say" in core.explain(policy, state, activity, NOON)
    for reason_state in (core.State(), state):
        assert "—" not in core.explain(policy, reason_state, activity, NOON)


# ---- the runtime -----------------------------------------------------------------------------


@pytest.fixture
def posted(env):  # noqa: F811
    class Calls(list):
        outcome = ("posted", "direct")
    calls = Calls()

    def poster(home, text, wake_id):
        calls.append((text, wake_id))
        return calls.outcome
    env.runtime.notice_poster = poster
    return calls


def open_and_change(env, issue_id="invoice-1042"):  # noqa: F811
    env.runtime.write_issue(issue_id, writer="test", title="Invoice 1042 unpaid", detail="Due Friday")
    env.runtime.write_issue(issue_id, writer="test", detail="Paid today", status="resolved")


def lines(env):  # noqa: F811
    return [json.loads(line) for line in env.runtime.decisions.path.read_text().splitlines()]


def test_an_issue_change_wakes_the_bot_without_the_appraisal(env, posted):  # noqa: F811
    lanes = sub("lanes")
    env.enable()
    env.arm()
    env.chat["activity"] = env.core.Activity(last_activity_ts=NOON - 600, last_human_ts=NOON - 600)
    open_and_change(env)
    env.lane.results = [lanes.LaneResult("settled", "x" * 32, reply="Invoice 1042 is paid.")]
    assert env.runtime.tick()["woke"] == "fake"
    assert env.asked == []                                     # no worth-waking review for news
    (message, _), = env.lane.sent
    assert "Invoice 1042 unpaid: resolved. Paid today" in message
    assert sub("issues").untold(env.state().issues) == [] and posted == []
    assert any(r["kind"] == "issues_told" for r in lines(env))


def test_a_silent_reply_to_an_issue_wake_becomes_one_line_from_the_companion(env, posted):  # noqa: F811
    lanes = sub("lanes")
    env.enable()
    env.arm()
    open_and_change(env)
    env.lane.results = [lanes.LaneResult("settled", "x" * 32, reply="[SILENT]")]
    env.runtime.tick()
    (text, wake_id), = posted
    assert text.startswith("Update on what I track for you: Invoice 1042 unpaid: resolved. Paid today")
    assert "because the bot's own reply came back empty" in text and "—" not in text
    assert wake_id == env.state().last_wake["id"]
    assert sub("issues").untold(env.state().issues) == []
    explained = [r for r in lines(env) if r["kind"] == "quiet_explained"]
    assert explained and explained[0]["status"] == "silent" and "Invoice" not in json.dumps(explained)


def test_an_explanation_that_cannot_be_posted_keeps_the_issue_untold(env, posted):  # noqa: F811
    lanes = sub("lanes")
    env.enable()
    env.arm()
    open_and_change(env)
    posted.outcome = ("deferred", "owner_without_mailbox")
    env.lane.results = [lanes.LaneResult("failed", "x" * 32, detail="exit code 1")]
    env.runtime.tick()
    assert len(sub("issues").untold(env.state().issues)) == 1
    assert any(r["kind"] == "explain_pending" for r in lines(env))
    env.clock.now += 31 * 60                                    # after the gap the change is tried again
    env.lane.results = [lanes.LaneResult("settled", "x" * 32, reply="It is paid.")]
    assert env.runtime.tick()["woke"] == "fake"


def test_a_broken_review_fails_open_while_issues_are_open(env):  # noqa: F811
    env.enable()
    env.arm()
    env.runtime.write_issue("taxes", writer="test", title="Tax form not filed")
    env.set_verdict(RuntimeError("provider down"))
    assert env.runtime.tick()["woke"] == "fake"
    assert any(r["kind"] == "appraisal_fail_open" for r in lines(env))
    (message, _), = env.lane.sent
    assert "Tax form not filed" in message


def test_a_malformed_review_is_logged_as_malformed_not_as_a_no(env):  # noqa: F811
    env.enable()
    env.arm()
    env.runtime.appraiser = lambda request: None
    assert env.runtime.tick() == {"skipped": "appraisal_error"}
    assert any(r["kind"] == "appraisal" and r.get("reason") == "malformed" for r in lines(env))


def test_routine_results_reach_the_review_and_the_prompt(env):  # noqa: F811
    env.enable()
    env.arm()
    env.src["routines"] = [dict(routine(name="Stack watchdog", text="Disk at 91% on oracle"),
                                ran_ts=NOON - HOUR)]
    env.runtime.tick()
    context = json.loads(env.asked[0]["input"][0]["text"])["context"]
    assert context["routine_results"] == [{"name": "Stack watchdog", "status": "ok", "found": "Disk at 91% on oracle"}]
    (message, _), = env.lane.sent
    assert 'routine "Stack watchdog" reported (ok)' in message.replace("'", '"')


def test_a_routine_that_works_again_is_told_through_an_issue_wake(env, posted):  # noqa: F811
    lanes = sub("lanes")
    env.enable()
    env.arm()
    env.chat["activity"] = env.core.Activity(last_activity_ts=NOON - 600, last_human_ts=NOON - 600)
    env.src["routines"] = [routine(failing=True, status="error")]
    assert env.runtime.tick() == {"waited": "not_due"}          # opening is quiet
    env.src["routines"] = [routine()]
    env.clock.now += 60
    env.lane.results = [lanes.LaneResult("settled", "x" * 32, reply="Good morning works again.")]
    assert env.runtime.tick()["woke"] == "fake"
    (message, _), = env.lane.sent
    assert 'Routine "Good morning" works again: resolved.' in message.replace("'", '"')
    assert [r["outcome"] for r in lines(env) if r["kind"] == "issue"] == ["opened", "resolved"]


def test_cli_issue_and_why(env, capsys):  # noqa: F811
    cli = sub("cli")
    env.enable()
    args = SimpleNamespace(action="issue", issue_id="invoice-1042", title="Invoice 1042 unpaid", detail="Due Friday",
                           source="crm", resolve=False, reopen=False, announce=None, settings=None, timezone=None)
    assert cli.execute(env.runtime, args) == 0
    assert json.loads(capsys.readouterr().out)["outcome"] == "opened"
    args.detail, args.resolve, args.title = "Paid", True, None
    assert cli.execute(env.runtime, args) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True, "id": "invoice-1042", "outcome": "resolved", "untold": 1}
    assert cli.execute(env.runtime, SimpleNamespace(action="why")) == 0
    assert "open item(s) changed" in capsys.readouterr().out
    bad = SimpleNamespace(**{**vars(args), "issue_id": None})
    assert cli.execute(env.runtime, bad) == 1


def test_the_issue_tool_opens_updates_and_resolves(env):  # noqa: F811
    tool = sub("tool")
    out = json.loads(tool.handle_issue(env.runtime, {"action": "update", "id": "nope", "detail": "x"}))
    assert out["ok"] is False and "open it first" in out["error"]
    assert json.loads(tool.handle_issue(env.runtime, {"action": "open", "id": "pr-7", "title": "PR 7 waits on review"}))["outcome"] == "opened"
    assert json.loads(tool.handle_issue(env.runtime, {"action": "resolve", "id": "pr-7", "detail": "Merged"}))["untold"] == 1
    listed = json.loads(tool.handle_issue(env.runtime, {"action": "list"}))["issues"]
    assert listed == [{"id": "pr-7", "title": "PR 7 waits on review", "detail": "Merged", "source": "agent",
                       "status": "resolved", "told": False}]
    assert json.loads(tool.handle_issue(env.runtime, {"action": "open", "id": "BAD ID", "title": "x"}))["ok"] is False


def test_status_shows_issue_counts_and_the_explanation(env):  # noqa: F811
    env.enable()
    env.runtime.write_issue("a", writer="test", title="A", announce=True)
    snap = env.runtime.snapshot()
    assert snap["issues"] == {"open": 1, "resolved": 0, "untold": 1}
    assert snap["explanation"].endswith("the bot is about to tell you.")


# ---- the notice lane ----------------------------------------------------------------------------


class NoticeApi:
    def __init__(self, live=False, owner=False, status="queued"):
        self.live, self.owner, self.status, self.sent = live, owner, status, []

    def find_canonical_live_owner(self, home):
        return {"lease_id": "l"} if self.live else None

    def find_canonical_owner(self, home):
        return {"lease_id": "l"} if (self.owner or self.live) else None

    def deliver_to_live_owner(self, home, owner, text, *, delivery_id, notice):
        self.sent.append((text, delivery_id, notice))
        return {"status": self.status}


def test_notice_goes_to_the_live_owner_as_a_no_turn_row(tmp_path):
    notice = sub("notice")
    api = NoticeApi(live=True)
    assert notice.post(tmp_path, "hello", "w" * 32, api=api) == ("queued", "live_owner")
    (_, delivery_id, meta), = api.sent
    assert len(delivery_id) == 64 and meta == {"delivery_id": delivery_id, "source": "companion",
                                                "notification_category": "result"}
    assert notice.notice_id("w" * 32) == delivery_id         # a retry finds the same receipt


def test_notice_is_written_directly_only_when_nobody_owns_the_chat(tmp_path):
    notice = sub("notice")
    written = []
    assert notice.post(tmp_path, "hello", "w" * 32, api=NoticeApi(owner=True),
                       direct=lambda *a: written.append(a)) == ("deferred", "owner_without_mailbox")
    assert written == []
    assert notice.post(tmp_path, "hello", "w" * 32, api=NoticeApi(),
                       direct=lambda home, text, meta: written.append(meta) or True) == ("posted", "direct")
    assert written[0]["source"] == "companion"


def test_notice_failures_never_raise(tmp_path):
    notice = sub("notice")

    class Broken(NoticeApi):
        def find_canonical_live_owner(self, home):
            raise OSError("registry locked")
    assert notice.post(tmp_path, "hello", "w" * 32, api=Broken()) == ("failed", "OSError")
