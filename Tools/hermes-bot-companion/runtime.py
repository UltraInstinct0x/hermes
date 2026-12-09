"""The thin adapter: one tick wires the pure core to files, sqlite, the model and the lanes.

tick() order, with the I/O named:
  arm      arming.beat            only the process the gateway:startup hook stamped goes on
  observe  sources + activity     digests -> event ledger; Bot Chat rows -> Activity
  decide   core.decide            the single rule; returns a reason when it does not wake
  gate     lanes.choose           no lane ready = no claim, no budget spent
  appraise ctx.llm (optional)     "worth waking?"; a no leaves the Bot Chat untouched
  claim    core.begin_wake        schedule and budget advance BEFORE calling out, never refunded
  deliver  lane.deliver           outside any lock
  settle   core.finish_wake       accepted -> settled / silent / failed on a later tick (poll)
  tidy     tidy.tidy_checkin      stamp the prompt row proactive_checkin; hide a [SILENT] turn

Every state change is one `Store.update` that re-decides under the lock, so the gateway's
observer and the operator CLI cannot double-claim.
"""
from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path

from . import appraisal, arming, core, notice, push, sources, tidy
from . import issues as issue_ledger
from .activity import read_activity
from .decisions import DecisionLog
from .lanes import LaneSet
from .store import Store

def _iso(ts):
    """Epoch seconds -> local ISO time for the decisions log (None stays None)."""
    from datetime import datetime, timezone
    return None if ts is None else datetime.fromtimestamp(ts, timezone.utc).astimezone().isoformat(timespec="seconds")


def resolve_home(default: Path) -> Path:
    """The profile home for THIS call: the turn's own scope when Hermes bound one (the model tool
    runs in whichever process serves the turn), else the registration-time home."""
    try:
        from hermes_constants import get_hermes_home_override
        override = get_hermes_home_override()
        if override:
            return Path(override).expanduser()
    except Exception:
        pass
    return Path(default)


def llm_appraiser(ctx):
    """appraiser(request_kwargs) -> {'useful', 'action'} through the host-owned model facade."""
    def run(request: dict) -> dict:
        result = ctx.llm.complete_structured(**request)
        usage = getattr(result, "usage", None)
        run.last_call = {"model": getattr(result, "model", ""),
                         "tokens": int(getattr(usage, "total_tokens", 0) or 0)}
        return appraisal.parse(result.content_type, result.parsed)
    run.last_call = {}
    return run


class Runtime:
    def __init__(self, ctx, home: Path, *, clock=time.time, lanes: LaneSet | None = None,
                 activity_reader=read_activity, source_reader=sources.collect,
                 appraiser=None, tidier=tidy.tidy_checkin,
                 notice_poster=notice.post, pusher=push.send):
        self.ctx, self.home, self.clock = ctx, Path(home), clock
        self.notice_poster, self.pusher = notice_poster, pusher
        self.lanes = lanes or LaneSet()
        self.activity_reader, self.source_reader = activity_reader, source_reader
        self.appraiser = appraiser if appraiser is not None else (llm_appraiser(ctx) if ctx else None)
        self.tidier = tidier
        self.store = Store(arming.state_dir(self.home))
        self.decisions = DecisionLog(arming.state_dir(self.home), clock=clock)
        self._last_seen: dict[str, object] = {}
        self.error: str | None = None
        self.closed = False
        self._tick_lock = threading.Lock()

    # ---- decisions log

    def _note(self, kind: str, **fields) -> None:
        self.decisions.write(kind, **fields)

    def _note_change(self, key: str, value, kind: str, **fields) -> None:
        """Log only when `value` differs from the last one seen for `key`: the 30 s tick would
        otherwise repeat the same 'not_due' line all day."""
        if self._last_seen.get(key) != value:
            self._last_seen[key] = value
            self._note(kind, **fields)

    # ---- lifecycle

    def close(self) -> None:
        self.closed = True

    # ---- the tick

    def tick(self) -> dict:
        if self.closed or not self._tick_lock.acquire(blocking=False):
            return {"skipped": "busy"}
        try:
            return self._tick()
        finally:
            self._tick_lock.release()

    def _tick(self) -> dict:
        now = self.clock()
        if not arming.beat(self.home, now=now):
            return {"skipped": "not_armed"}
        self._note_change("armed", True, "armed", armed=True, profile=self.home.name)
        policy, valid, _ = self.store.load()
        if not valid:
            return {"skipped": "policy_invalid"}
        self._settle(now)
        self._tidy(now)
        if not policy.enabled:
            return {"skipped": "disabled"}
        try:
            activity, tail = self.activity_reader(self.home)
            src = self.source_reader(self.home)
        except Exception:
            return {"skipped": "unreadable"}

        signals = sources.harness_signals(self.home, max(activity.last_human_ts, now - policy.event_ttl_seconds), now)
        authorized = {core.event_id("external_chat", key) for key, _ in signals}
        lost_wakes: list = []

        def observe(policy, state):
            lost = dict(state.last_wake) if core.recover_unfinished(state, now) else None
            if lost:
                # before this line existed a lost wake only showed as `uncertain` in `status`
                lost_wakes.append(lost)
                self._note("wake_lost", wake_id=lost.get("id"), lane=lost.get("lane"), status="uncertain",
                           trigger=lost.get("kind"), elapsed_s=int(now - lost.get("ts", now)))
            for issue_id, outcome in issue_ledger.sync_routines(state.issues, src.get("routines", []), now):
                self._note("issue", issue_id=issue_id, outcome=outcome, trigger="routine")
            issue_ledger.prune(state.issues, now)
            quiet = (not activity.busy and now - activity.last_activity_ts >= policy.debounce_seconds
                     and now - state.last_nudge_ts >= max(policy.debounce_seconds, 600))
            admitted = core.absorb_digests(state, policy, src["digests"], now, settled=quiet)
            if admitted:
                self._note("events_admitted", count=admitted, trigger="context_changed")
            for event_id, event in list(state.events.items()):
                if event["kind"] == "external_chat" and event["status"] == "pending" and event_id not in authorized:
                    del state.events[event_id]
            if quiet and state.bound:
                expire_before = max(state.bound_at, activity.last_human_ts, now - policy.event_ttl_seconds)
                admitted = sum(
                    core.admit_event(state, policy, "external_chat", key, ts)
                    for key, ts in reversed(signals[:64]) if ts > expire_before
                )
                if admitted:
                    self._note("events_admitted", count=admitted, trigger="external_chat")
            core.expire_events(state, policy, now)
            return policy, core.decide(policy, state, activity, now)

        decision = self.store.update(observe)
        for lost in lost_wakes:
            if lost.get("issues"):
                self._explain_issue_wake(lost, "uncertain")
        self._note_change("decision", (decision.action, decision.reason), "decision", action=decision.action,
                          reason=decision.reason, retry_at=_iso(decision.due_at), nudges=decision.nudges,
                          elapsed_s=int(decision.elapsed_seconds), issues=len(decision.issues))
        if decision.action != "wake":
            return {"waited": decision.reason}
        return self._wake(policy, decision, activity, tail, src, now)

    def _wake(self, policy, decision, activity, tail, src, now) -> dict:
        lane, why = self.lanes.choose(self.home)
        if lane is None:
            self._note_change("lane", why, "lane_blocked", reason=why, trigger=decision.reason)
            self._note_skip(now, why)
            return {"waited": why}
        self._last_seen.pop("lane", None)
        action = None
        issues = self.store.load()[2].issues
        if decision.issues:
            # an open issue changed: no worth-waking review (the change IS the reason) and no [SILENT]
            message = core.build_issue_prompt(
                policy, now, [issues[i] for i, _ in decision.issues if i in issues])
        else:
            open_items = [i for i in issue_ledger.public_view(issues) if i["status"] == "open"]
            if policy.appraise and decision.reason != "operator_request":
                verdict = self._appraise(policy, decision, activity, tail, src, open_items)
                if verdict is None and open_items:
                    # fail open: a broken review must not swallow a wake while open issues exist
                    self._note("appraisal_fail_open", trigger=decision.reason, issues=len(open_items))
                elif verdict is None or verdict["useful"] is not True:
                    reason = "appraisal_error" if verdict is None else "not_worth_waking"
                    claimed = self._claim(now, decision, lambda s, d: core.skip_wake(s, d, now, reason))
                    self._note("wake_skipped", reason=reason, trigger=decision.reason, nudges=decision.nudges,
                               status="recorded" if claimed else "changed_under_us")
                    return {"skipped": reason}
                else:
                    action = verdict["action"]
            message = core.build_wake_prompt(policy, decision, now, appraisal_action=action,
                                             followups=self._followups(open_items, activity, src))
        wake_id = uuid.uuid4().hex  # 32 hex: also a valid bot_live_delivery id
        if not self._claim(now, decision, lambda s, d: core.begin_wake(
                s, d, now, lane.name, wake_id, prompt=message)):
            self._note("wake_not_claimed", reason="changed_under_us", trigger=decision.reason)
            return {"waited": "changed_under_us"}
        self._note("wake_claimed", wake_id=wake_id, lane=lane.name, trigger=decision.reason,
                   nudges=decision.nudges, events=len(decision.event_ids), verdict_action=action,
                   issues=len(decision.issues),
                   wakes_today=core.status_view(policy, self.store.load()[2], activity, now)["wakes_today"])
        result = lane.deliver(self.home, message, wake_id)
        self._apply_result(wake_id, result, lane=lane.name)
        self._tidy(self.clock())   # a synchronous lane has already finished its turn
        return {"woke": lane.name, "status": result.status}

    def _claim(self, now, decision, apply) -> bool:
        """Re-decide under the lock; apply only when the decision still stands."""
        def run(policy, state):
            activity, _ = self.activity_reader(self.home)
            again = core.decide(policy, state, activity, now)
            if again.action != "wake":
                return policy, False
            apply(state, again)
            return policy, True
        try:
            return bool(self.store.update(run))
        except Exception:
            return False

    def _note_skip(self, now, reason) -> None:
        def run(policy, state):
            state.last_skip = {"ts": now, "reason": reason}
            return policy, None
        self.store.update(run)

    @staticmethod
    def _followups(open_items, activity, src) -> list:
        """Concrete threads for an idle check-in: open issues, then routines that reported since the
        last exchange. Labels only; the agent reads the details in its own chat and tools."""
        recent = appraisal.recent_routines(src.get("routines", []), activity.last_human_ts)
        return ([i["title"] for i in open_items]
                + [f'routine "{r["name"]}" reported ({r.get("status") or "done"})' for r in recent if r.get("text")])

    def _appraise(self, policy, decision, activity, tail, src, open_items=()):
        context = appraisal.build_context(
            src["memory"], src["schedule"], tail, quiet_seconds=decision.elapsed_seconds,
            nudges=decision.nudges, events=len(decision.event_ids),
            routines=appraisal.recent_routines(src.get("routines", []), activity.last_human_ts),
            open_issues=open_items)
        if not appraisal.has_evidence(context):
            self._note("appraisal", useful=False, reason="no_evidence", trigger=decision.reason)
            return dict(appraisal.SILENT_RESULT)
        try:
            if self.appraiser is None:
                self._note("appraisal", reason="no_model", trigger=decision.reason)
                return None
            verdict = self.appraiser(appraisal.build_request(context, policy.appraisal_task))
        except Exception as exc:  # the class name only: provider text may echo the prompt
            self._note("appraisal", reason="error", detail=type(exc).__name__, trigger=decision.reason,
                       task=policy.appraisal_task or "main")
            return None
        call = getattr(self.appraiser, "last_call", None) or {}
        if verdict is None:
            self._note("appraisal", reason="malformed", trigger=decision.reason,
                       task=policy.appraisal_task or "main", model=call.get("model"), tokens=call.get("tokens"))
            return None
        self._note("appraisal", useful=verdict.get("useful"), verdict_action=verdict.get("action"),
                   trigger=decision.reason, task=policy.appraisal_task or "main",
                   model=call.get("model"), tokens=call.get("tokens"),
                   count=len(context["routine_results"]), issues=len(context["open_issues"]))
        return verdict

    def dry_run_appraisal(self) -> dict:
        """Operator: run the worth-waking review once on the real context. Nothing is claimed,
        scheduled, budgeted or delivered; the verdict, task, model and token count are returned
        and logged (never the context)."""
        policy, _valid, _state = self.store.load()
        activity, tail = self.activity_reader(self.home)
        src = self.source_reader(self.home)
        quiet = max(0.0, self.clock() - activity.last_activity_ts)
        decision = core.Decision(action="wait", reason="operator_dry_run", elapsed_seconds=quiet)
        verdict = self._appraise(policy, decision, activity, tail, src)
        call = getattr(self.appraiser, "last_call", None) or {}
        return {"dry_run": True, "verdict": verdict, "task": policy.appraisal_task or "main",
                "model": call.get("model"), "tokens": call.get("tokens")}

    def _apply_result(self, wake_id: str, result, lane: str = "") -> None:
        status = result.status
        if status == "settled":
            status = "silent" if core.is_silent_reply(result.reply) else "settled"
        self._note("delivery", wake_id=wake_id, lane=lane, status=status, delivery_id=result.delivery_id,
                   detail=result.detail, reply_len=len(result.reply or ""), silent=status == "silent")

        def run(policy, state):
            released, wake, told = False, None, 0
            try:
                core.finish_wake(state, wake_id, status, delivery_id=result.delivery_id)
                core.mark_tidy_pending(state, wake_id)
                if status == "failed" and getattr(result, "never_ran", False):
                    released = core.release_unrun_wake(state, wake_id)
                wake = dict(state.last_wake)
                if status == "settled" and wake.get("issues"):
                    told = issue_ledger.mark_told(state.issues, wake["issues"])
            except ValueError:
                pass  # a newer wake replaced it; nothing to record
            return policy, (released, state.unrun_streak, wake, told)
        released, streak, wake, told = self.store.update(run)
        if getattr(result, "never_ran", False):
            # the agent never saw this wake: say so, and whether it may be tried again
            self._note("wake_released" if released else "wake_dropped", wake_id=wake_id, lane=lane,
                       reason=result.detail, count=streak)
        if told:
            self._note("issues_told", wake_id=wake_id, count=told)
        if status == "settled" and wake is not None:
            self._push(wake_id, result.reply)
        if wake and wake.get("issues") and status in ("silent", "failed", "uncertain") and not released:
            self._explain_issue_wake(wake, status)

    def _push(self, message_id: str, text: str) -> None:
        """Hand a real message to the BFF so a phone nobody is looking at can show it. One attempt."""
        if not (text or "").strip():
            return
        try:
            status, detail = self.pusher(self.home, message_id, text)
        except Exception as exc:
            status, detail = "failed", type(exc).__name__
        self._note("push", wake_id=message_id[:32], status=status, detail=detail)

    _WHY_QUIET = {
        "silent": "the bot's own reply came back empty",
        "failed": "the bot could not write it itself",
        "uncertain": "the bot's own reply did not arrive",
    }

    def _explain_issue_wake(self, wake: dict, status: str) -> None:
        """The owner asked to hear about these changes and the bot's turn did not carry them: post the
        change itself as one plain line from the Companion, then count it as told."""
        _, _, state = self.store.load()
        revs = [pair for pair in wake.get("issues", []) if pair[0] in state.issues]
        if not revs:
            return
        lines = " ".join(issue_ledger.change_line(state.issues[i]) for i, _ in revs)
        text = f"Update on what I track for you: {lines} (Posted by the Companion because {self._WHY_QUIET[status]}.)"
        outcome, detail = self.notice_poster(self.home, text, wake["id"])
        if outcome in (notice.POSTED, notice.QUEUED):
            self.store.update(lambda policy, st: (policy, issue_ledger.mark_told(st.issues, revs)))
            self._push(notice.notice_id(wake["id"]), text)
        self._note("quiet_explained" if outcome in (notice.POSTED, notice.QUEUED) else "explain_pending",
                   wake_id=wake["id"], status=status, outcome=outcome, detail=detail, count=len(revs))

    def _settle(self, now: float) -> None:
        """Poll an accepted (queued) delivery until the owner settles it."""
        _, _, state = self.store.load()
        wake = state.last_wake
        if not wake or wake.get("status") != "accepted":
            return
        lane = self.lanes.by_name(wake.get("lane", ""))
        result = lane.poll(self.home, wake.get("delivery_id", "")) if lane else None
        if (result is None or result.status == "accepted") and hasattr(lane, "reclaim"):
            # still queued: an owner that is gone or never claims it must not swallow the wake
            result = lane.reclaim(self.home, wake.get("delivery_id", ""), now - wake.get("ts", now))
        if result is not None and result.status in ("settled", "failed"):
            self._apply_result(wake["id"], result, lane=wake.get("lane", ""))

    def _tidy(self, now: float) -> None:
        """After a settled check-in: stamp its prompt row and hide it when the agent said [SILENT].
        Retries on later ticks (the turn may still be writing), gives up after a few tries or two hours;
        a failure never reaches the observer."""
        def pick(policy, state):
            wake = core.tidy_due(state, now)
            return policy, (wake["id"], wake["prompt"]) if wake else None
        target = self.store.update(pick)
        if target is None:
            return
        wake_id, prompt = target
        try:
            result = self.tidier(self.home, prompt, wake_id)
        except Exception as exc:
            result = tidy.TidyResult("retry", f"error: {type(exc).__name__}")

        def record(policy, state):
            wake = state.last_wake
            if wake and wake.get("id") == wake_id:
                if result.status == "done":
                    wake["tidy"] = "done"
                else:
                    wake["tidy_tries"] = wake.get("tidy_tries", 0) + 1
            return policy, None
        self.store.update(record)
        self._note("tidy", wake_id=wake_id, status=result.status, detail=result.detail,
                   stamped=result.stamped, hidden_rows=result.hidden)

    # ---- views and operator actions (the CLI and the tool call these)

    def snapshot(self) -> dict:
        now = self.clock()
        policy, valid, state = self.store.load()
        try:
            activity, _ = self.activity_reader(self.home)
        except Exception:
            activity = core.Activity(exists=False)
        view = core.status_view(policy, state, activity, now)
        view.update(policy_valid=valid, profile=self.home.name,
                    arming=arming.describe(self.home, now=now),
                    observer_error=self.error)
        return view

    def update_policy(self, changes: dict) -> core.Policy:
        def run(policy, state):
            new = core.apply_changes(policy, changes)
            before, after = policy.to_dict(), new.to_dict()
            return new, (new, sorted(k for k in after if after[k] != before.get(k)))
        new, changed = self.store.update(run)
        if changed:
            self._note("policy_changed", changed=changed)
        return new

    def bind(self) -> None:
        """Bind the profile's canonical Bot Chat. Needs it to exist; enabling is separate."""
        activity, _ = self.activity_reader(self.home)
        if not activity.exists:
            raise ValueError("this profile has no Bot Chat yet: open the bot in the app once")
        now = self.clock()

        def run(policy, state):
            state.bound, state.bound_at = True, now
            state.nudges, state.last_nudge_ts = 0, 0.0
            return policy, None
        self.store.update(run)
        self._note("bound")

    def unbind(self) -> None:
        def run(policy, state):
            state.bound = False
            return core.apply_changes(policy, {"enabled": False}), None
        self.store.update(run)
        self._note("unbound")

    def write_issue(self, issue_id: str, *, writer: str, **fields) -> dict:
        """Open, update or resolve one issue (CLI, model tool). Returns {id, outcome, untold}."""
        now = self.clock()

        def run(policy, state):
            outcome = issue_ledger.upsert(state.issues, issue_id, now=now, **fields)
            return policy, (outcome, len(issue_ledger.untold(state.issues)))
        outcome, untold = self.store.update(run)
        self._note("issue", issue_id=issue_id, outcome=outcome, trigger=writer, issues=untold)
        return {"id": issue_id, "outcome": outcome, "untold": untold}

    def list_issues(self) -> list:
        return issue_ledger.public_view(self.store.load()[2].issues)

    def report(self, days: float = 7.0) -> dict:
        """The decisions log as a funnel over the last `days`: due, stopped (and why), claimed, delivered."""
        from .decisions import summarize
        return {"days": days, **summarize(self.decisions.read(self.clock() - days * 86400))}

    TEST_LINE = "Companion test: this line came from the box without a model call. If you can read it, the way into this chat works."

    def test_line(self) -> dict:
        """Operator: post one fixed Companion line into the Bot Chat and push it, with no model and no turn.
        Proves the notice lane, both clients' rendering and the phone alert for free."""
        wake_id = uuid.uuid4().hex
        outcome, detail = self.notice_poster(self.home, self.TEST_LINE, wake_id)
        self._note("test_line", wake_id=wake_id, outcome=outcome, detail=detail)
        if outcome in (notice.POSTED, notice.QUEUED):
            self._push(notice.notice_id(wake_id), self.TEST_LINE)
        return {"outcome": outcome, "detail": detail}

    def explain(self) -> str:
        """One sentence for the owner: why the bot is quiet right now."""
        return self.snapshot()["explanation"]

    def request_wake(self) -> None:
        """Operator: ask the owning process to check in on its next tick (schedule bypassed once)."""
        def run(policy, state):
            if not state.bound:
                raise ValueError("bind the Bot Chat first")
            state.force_next = True
            return policy, None
        self.store.update(run)
        self._note("operator_wake_requested")
