"""The thin adapter that wires the pure core to files, sqlite, the model, the vault and mem0.

Flow of one distillation (distill):
  gate     source not skipped; window after the session's high-water mark has >= min_turns turns
  cap      at most max_per_day model calls per local day (spent before the call, never refunded)
  model    ONE stateless aux-task call over <= max_messages / max_chars of redacted user+assistant text
  deliver  vault note (create, or append to the same-day same-slug note) and mem0 facts
  ledger   the high-water mark advances, so the same messages are never distilled twice

Everything that can fail ends as a content-free log line plus, where useful, a bounded spool item.
Hook handlers never raise and never do model or disk-heavy work on the agent's thread: they write a
tiny spool item and wake one short-lived worker thread.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from pathlib import Path

from . import adapters, core

RETRY_BACKOFF_SECONDS = 120
ACTIVE_WINDOW_SECONDS = 180


def default_redactor():
    """Hermes' own redaction helper when importable (forced: egress boundary), else None."""
    try:
        from agent.redact import redact_sensitive_text
        return lambda text: redact_sensitive_text(text, force=True)
    except Exception:
        return None


def profile_name(home: Path) -> str:
    return core.slugify(Path(home).name.lstrip(".")) or "default"


class Fabric:
    def __init__(self, ctx, home: Path, *, clock=time.time, background: bool = True, redactor=None,
                 vault_factory=None, mem0_factory=None, db=None, settings_fn=None, gbrain=None):
        self.ctx, self.home, self.clock, self.background = ctx, Path(home), clock, background
        self.profile = profile_name(self.home)
        self.redactor = redactor if redactor is not None else default_redactor()
        self._vault_factory = vault_factory or (lambda settings: adapters.Vault(settings.vault_dir))
        self._mem0_factory = mem0_factory or self._default_mem0
        self.db = db or adapters.StateDb(self.home)
        self.gbrain = gbrain if gbrain is not None else adapters.GbrainSearch()
        self._settings_fn = settings_fn or self._settings_from_ctx
        directory = adapters.state_dir(self.home)
        self.log = adapters.DecisionLog(directory, clock=clock)
        self.ledger = adapters.Ledger(directory)
        self.spool = adapters.Spool(directory, clock=clock)
        self._local = threading.local()
        self._work_lock = threading.Lock()
        self._thread_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._seen_requests: deque = deque(maxlen=64)
        self._turns: dict = {}              # session id -> substantive turns since its last distillation (-1: ignored)
        self._cached_settings: tuple = (0.0, None)

    # ---- settings and clients

    def _settings_from_ctx(self) -> core.Settings:
        return core.parse_settings(lambda key, default=None: self.ctx.get_config(key, default))

    def settings(self) -> core.Settings:
        try:
            return self._settings_fn()
        except Exception:
            return core.Settings()

    def _default_mem0(self, settings: core.Settings):
        return adapters.Mem0Client(adapters.load_mem0_config(self.home),
                                   agent_id=settings.agent_for_mem0(self.profile))

    # ---- hook entry points (never raise)

    def on_finalize(self, **kw) -> None:
        try:
            sid = str(kw.get("old_session_id") or kw.get("session_id") or "")
            if sid:
                self.submit(sid, "finalize")
        except Exception as exc:
            self.log.write("hook_error", step="finalize", detail=type(exc).__name__)

    def _turn_settings(self) -> core.Settings:
        """Settings for the per-turn hook: re-read at most once a minute, so a turn costs no config IO."""
        stamp, cached = self._cached_settings
        if cached is None or self.clock() - stamp > 60:
            cached = self.settings()
            self._cached_settings = (self.clock(), cached)
        return cached

    def on_turn_end(self, **kw) -> None:
        """on_session_end: fires after EVERY turn. Counts substantive turns per session and queues a
        checkpoint distillation every `checkpoint_every_turns` (0 = off). Cheap by design: a dict
        increment; the first sight of a session in this process seeds its count from state.db."""
        try:
            if kw.get("completed") is not True or kw.get("interrupted") or kw.get("failed"):
                return
            sid = str(kw.get("session_id") or "")
            every = self._turn_settings().checkpoint_every_turns
            if not sid or every <= 0:
                return
            count = self._turns.get(sid)
            if count is None:
                count = self._seed_turns(sid)
            if count < 0:
                return
            count += 1
            if count >= every:
                self._turns[sid] = 0
                self.submit(sid, "checkpoint")
            else:
                self._turns[sid] = count
        except Exception as exc:
            self.log.write("hook_error", step="turn", detail=type(exc).__name__)

    def _seed_turns(self, sid: str) -> int:
        if len(self._turns) > 200:
            self._turns.clear()
        count = -1
        try:
            session = self.db.session(sid)
            if session and str(session.get("source", "")).lower() not in self.settings().skip_sources:
                after = int(core.session_entry(self.ledger.load(), sid).get("last_id", 0))
                rows = sorted(self.db.messages(sid, after_id=after, limit=2000), key=lambda r: r["id"])
                count = core.count_turns(rows)
        except Exception:
            count = -1
        self._turns[sid] = count
        return count

    def on_aux_call(self, **kw) -> None:
        """pre_auxiliary_call: the compaction signal. Only the task name and ids are looked at; the
        request messages (the transcript being summarised) are never read here."""
        try:
            if kw.get("aux_task") != "compression" or getattr(self._local, "busy", False):
                return
            if not self._turn_settings().on_compaction:
                return
            if int(kw.get("retry_count") or 0) != 0:
                return
            request_id = str(kw.get("api_request_id") or "")
            if request_id and request_id in self._seen_requests:
                return
            self._seen_requests.append(request_id)
            sid = str(kw.get("session_id") or "") or self._infer_session()
            if not sid:
                self.log.write("event_dropped", reason="compaction", detail="no_session")
                return
            self.submit(sid, "compaction")
        except Exception as exc:
            self.log.write("hook_error", step="compaction", detail=type(exc).__name__)

    def _in_scope(self) -> bool:
        """False when this call runs inside another profile's scope (a shared serve process)."""
        try:
            from hermes_constants import get_hermes_home_override
            override = get_hermes_home_override()
        except Exception:
            return True
        try:
            return not override or Path(override).expanduser().resolve() == self.home.resolve()
        except OSError:
            return False

    def _infer_session(self) -> str:
        """Turn-less compaction (a manual /compact may run outside a turn): the one session with a
        message in the last few minutes, or nothing when that is ambiguous or another profile's."""
        if not self._in_scope():
            return ""
        ids = self.db.newest_active(within_seconds=ACTIVE_WINDOW_SECONDS, now=self.clock())
        return ids[0] if len(ids) == 1 else ""

    # ---- queue

    def submit(self, session_id: str, reason: str) -> None:
        for _name, item in self.spool.items():
            if item.get("kind") == "distill" and item.get("session") == session_id:
                self._kick()
                return
        settings = self.settings()
        self.spool.put({"kind": "distill", "session": session_id, "reason": reason, "attempts": 0,
                        "not_before": 0}, keep=settings.spool_max)
        self.log.write("queued", session=core.short(session_id), reason=reason)
        self._kick()

    def _kick(self) -> None:
        if not self.background:
            return
        with self._thread_lock:
            if self._thread is not None:
                return
            self._thread = threading.Thread(target=self._run, name="fabric-distill", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        try:
            while True:
                processed = self.drain()
                with self._thread_lock:
                    if processed == 0 or not self._ready():
                        self._thread = None
                        return
        except Exception as exc:  # never let the worker die noisily
            self.log.write("worker_error", detail=type(exc).__name__)
            with self._thread_lock:
                self._thread = None

    def _ready(self) -> list:
        now = self.clock()
        return [(n, i) for n, i in self.spool.items() if float(i.get("not_before", 0)) <= now]

    def start(self) -> None:
        """Called at registration: pick up anything a previous process left behind."""
        if self.spool.items():
            self._kick()

    def drain(self, max_items: int = 5) -> int:
        """Process up to `max_items` ready spool items. Returns how many were attempted."""
        if not self._work_lock.acquire(blocking=False):
            return 0
        try:
            settings = self.settings()
            done = 0
            for name, item in self._ready()[:max_items]:
                done += 1
                try:
                    self._process(name, item, settings)
                except Exception as exc:
                    self._retry_later(name, item, settings, type(exc).__name__)
            return done
        finally:
            self._work_lock.release()

    def _expired(self, item: dict, settings: core.Settings) -> bool:
        return (int(item.get("attempts", 0)) >= settings.spool_attempts
                or self.clock() - float(item.get("created", 0)) > settings.spool_max_age_days * 86400)

    def _retry_later(self, name: str, item: dict, settings: core.Settings, detail: str) -> None:
        item = {**item, "attempts": int(item.get("attempts", 0)) + 1}
        if self._expired(item, settings):
            self.spool.remove(name)
            self.log.write("spool_dropped", status=item.get("kind"), attempts=item["attempts"], detail=detail)
            return
        item["not_before"] = self.clock() + RETRY_BACKOFF_SECONDS * item["attempts"]
        self.spool.update(name, item)
        self.log.write("retry_later", status=item.get("kind"), attempts=item["attempts"], detail=detail)

    def _process(self, name: str, item: dict, settings: core.Settings) -> None:
        if item.get("kind") == "deliver":
            result = self._deliver(item, settings)
            if result["pending"]:
                self._retry_later(name, {**item, **result["entry"]}, settings, "deliver_pending")
            else:
                self.spool.remove(name)
            return
        result = self.distill(item["session"], item.get("reason", "queued"), _settings=settings)
        if result["status"] in ("llm_error", "state_unavailable"):
            self._retry_later(name, item, settings, result["status"])
        else:
            self.spool.remove(name)

    # ---- the distillation

    def distill(self, session_id: str, reason: str, *, tag: str = "", dry: bool = False,
                _settings: core.Settings | None = None) -> dict:
        settings = _settings or self.settings()
        sid = core.short(session_id)
        try:
            session = self.db.session(session_id)
        except Exception:
            self.log.write("distill", session=sid, reason=reason, status="state_unavailable")
            return {"status": "state_unavailable"}
        if session is None:
            self.log.write("distill", session=sid, reason=reason, status="no_session")
            return {"status": "no_session"}
        if str(session.get("source", "")).lower() in settings.skip_sources:
            self.log.write("distill", session=sid, reason=reason, status="skipped_source", source=session["source"])
            return {"status": "skipped_source"}
        after = int(core.session_entry(self.ledger.load(), session_id).get("last_id", 0))
        try:
            rows = self.db.messages(session_id, after_id=after, limit=settings.max_messages * 3)
        except Exception:
            self.log.write("distill", session=sid, reason=reason, status="state_unavailable")
            return {"status": "state_unavailable"}
        window = core.select_window(rows, settings, after_id=after, redactor=self.redactor)
        base = {"turns": window.turns, "chars": window.chars, "messages": len(window.lines)}
        if not window.lines:
            self.log.write("distill", session=sid, reason=reason, status="nothing_new")
            return {"status": "nothing_new", **base}
        if window.turns < settings.min_turns:
            self.log.write("distill", session=sid, reason=reason, status="trivial", turns=window.turns)
            return {"status": "trivial", **base}
        if dry:
            return {"status": "dry", **base}
        day, stamp = core.local_day(self.clock(), settings.timezone)
        spent = self.ledger.update(lambda led: (core.spend_call(led, day), True)[1]
                                   if core.under_cap(led, day, settings) else False)
        if not spent:
            self.log.write("distill", session=sid, reason=reason, status="capped",
                           calls_today=core.calls_on(self.ledger.load(), day))
            return {"status": "capped", **base}
        try:
            dist, meta = self._call_model(core.build_request(window, settings, reason=reason))
        except Exception as exc:
            self.log.write("distill", session=sid, reason=reason, status="llm_error", detail=type(exc).__name__,
                           task=settings.task)
            return {"status": "llm_error", **base}
        self.log.write("model", session=sid, task=settings.task, model=meta.get("model"), tokens=meta.get("tokens"),
                       turns=window.turns, chars_in=window.chars)
        if dist is None:
            self.log.write("distill", session=sid, reason=reason, status="llm_error", detail="bad_answer")
            return {"status": "llm_error", **base}
        self._turns[session_id] = 0 if self._turns.get(session_id, 0) >= 0 else -1
        if dist.skip:
            self._advance(session_id, window.last_id, "", "", stamp)
            self.log.write("distill", session=sid, reason=reason, status="nothing_durable")
            return {"status": "nothing_durable", **base}
        known = core.session_entry(self.ledger.load(), session_id)
        slug = known.get("slug") or dist.slug or f"session-{core.slugify(session_id)[-8:] or 'x'}"
        entry = {"kind": "deliver", "session": session_id, "dist": dist.to_dict(), "date": day, "stamp": stamp,
                 "slug": slug, "tag": core.clean_tag(tag), "vault_done": False, "mem0_done": False,
                 "relpath": str(known.get("note") or ""), "attempts": 0, "not_before": 0}
        result = self._deliver(entry, settings)
        relpath = result["entry"].get("relpath") or core.note_relpath(settings.agent_for_vault(self.profile), day, slug)
        self._advance(session_id, window.last_id, slug, relpath, stamp)
        if result["pending"]:
            self.spool.put({**entry, **result["entry"], "not_before": self.clock() + RETRY_BACKOFF_SECONDS},
                           keep=settings.spool_max)
        self.log.write("distill", session=sid, reason=reason, status="spooled" if result["pending"] else "done",
                       facts=len(dist.facts))
        return {"status": "spooled" if result["pending"] else "done", "slug": slug, "note": relpath,
                "date": day, "facts": len(dist.facts), "model": meta.get("model"), "tokens": meta.get("tokens"),
                "vault": result["entry"]["vault_done"], "mem0": result["entry"]["mem0_done"], **base}

    def _advance(self, session_id: str, last_id: int, slug: str, relpath: str, stamp: str) -> None:
        self.ledger.update(lambda led: core.record_session(led, session_id, last_id=last_id, slug=slug,
                                                           note=relpath, stamp=stamp))

    def _call_model(self, request: dict):
        llm = getattr(self.ctx, "llm", None)
        if llm is None:
            raise RuntimeError("no_llm")
        self._local.busy = True  # our own call must not look like a compaction to on_aux_call
        try:
            result = llm.complete_structured(**request)
        finally:
            self._local.busy = False
        usage = getattr(result, "usage", None)
        meta = {"model": getattr(result, "model", ""), "tokens": int(getattr(usage, "total_tokens", 0) or 0)}
        return core.parse_distillation(getattr(result, "content_type", None), getattr(result, "parsed", None)), meta

    # ---- delivery

    def _deliver(self, entry: dict, settings: core.Settings) -> dict:
        """Vault note then mem0 facts. Returns {"pending": bool, "entry": {vault_done, mem0_done}}."""
        dist = core.Distillation(**entry["dist"])
        sid = core.short(entry["session"])
        vault_done, mem0_done = bool(entry.get("vault_done")), bool(entry.get("mem0_done"))
        relpath = str(entry.get("relpath") or "")
        extra = tuple(dict.fromkeys([*settings.extra_tags, *([entry["tag"]] if entry.get("tag") else [])]))
        ref = core.session_ref(entry["session"])
        if not vault_done:
            try:
                vault = self._vault_factory(settings)
                existing = vault.read(relpath) if relpath else None
                matched = "session" if existing is not None else ""
                if existing is None:
                    relpath, matched = self._find_note(vault, settings, dist, entry, sid)
                    existing = vault.read(relpath)
                if existing is None:
                    text = core.render_note(dist, agent=settings.agent_for_vault(self.profile), date=entry["date"],
                                            extra_tags=extra, profile=self.profile, session=ref)
                else:
                    text = core.merge_note(existing, dist, stamp=f"{entry['date']} {entry['stamp']}",
                                           extra_tags=extra, session=ref)
                if text != existing:
                    vault.write(relpath, text)
                vault_done = True
                self.log.write("vault", session=sid, status="ok", created=existing is None,
                               merged=existing is not None, matched=matched or None,
                               note_bytes=len(text.encode("utf-8")))
            except Exception as exc:
                self.log.write("vault", session=sid, status="failed", detail=type(exc).__name__)
        if not mem0_done:
            facts = core.fact_texts(dist)
            if not settings.mem0 or not facts:
                mem0_done = True
            else:
                try:
                    client = self._mem0_factory(settings)
                    metadata = {"source": "fabric-plugin", "session_note": entry["slug"],
                                "session_note_date": entry["date"],
                                **({"tag": entry["tag"]} if entry.get("tag") else {})}
                    fresh, refreshed = (self._refresh_known(client, facts, entry["date"])
                                        if settings.fact_dedup else (facts, 0))
                    infer = self._add_facts(client, fresh, metadata, settings, sid) if fresh else None
                    mem0_done = True
                    self.log.write("mem0", session=sid, status="ok", facts=len(fresh), deduped=refreshed, infer=infer)
                except Exception as exc:
                    self.log.write("mem0", session=sid, status="failed", detail=type(exc).__name__, facts=len(facts))
        return {"pending": not (vault_done and mem0_done),
                "entry": {"vault_done": vault_done, "mem0_done": mem0_done, "relpath": relpath}}

    def _find_note(self, vault, settings: core.Settings, dist: core.Distillation, entry: dict, sid: str) -> tuple:
        """Write discipline, done by code: the note to update, else today's new path. Order: today's note
        with this slug, an earlier note with the same slug, then a gbrain keyword hit on this agent's
        session notes. Returns (relpath, how it matched; "" = create)."""
        agent = settings.agent_for_vault(self.profile)
        today = core.note_relpath(agent, entry["date"], entry["slug"])
        if vault.read(today) is not None:
            return today, "same_day"
        if not settings.concept_search:
            return today, ""
        names = vault.names(agent)
        name = core.note_with_slug(names, entry["slug"])
        if name:
            return f"{agent}/{name}", "slug"
        try:
            output = self.gbrain.search(dist.title or entry["slug"].replace("-", " "))
            name = core.note_from_gbrain(output, names, agent, settings.concept_min_score)
        except Exception as exc:
            self.log.write("concept", session=sid, status="gbrain_failed", detail=type(exc).__name__)
            name = None
        return (f"{agent}/{name}", "gbrain") if name else (today, "")

    @staticmethod
    def _refresh_known(client, facts: list, date: str) -> tuple:
        """A fact this agent already stored in near-identical words gets a dated `[confirmed ...]`
        marker in place instead of a duplicate entry. Returns (facts still to add, refreshed count)."""
        fresh, refreshed = [], 0
        for fact in facts:
            hits = client.search(fact, top_k=5)
            hit = next((h for h in hits if h.get("id") and core.same_fact(fact, h.get("memory") or "")), None)
            if hit is None:
                fresh.append(fact)
                continue
            client.update(hit["id"], core.confirmed(hit.get("memory") or fact, date))
            refreshed += 1
        return fresh, refreshed

    def _add_facts(self, client, facts: list, metadata: dict, settings: core.Settings, sid: str) -> bool:
        """infer=True lets mem0 merge near-duplicates; if its extractor fails (a 5xx from the self-hosted
        API) the facts are stored verbatim instead of being lost or retried forever."""
        if settings.mem0_infer:
            try:
                client.add(facts, metadata=metadata, infer=True)
                return True
            except Exception as exc:
                if not str(exc).startswith("http 5"):
                    raise
                self.log.write("mem0", session=sid, status="infer_fallback", detail=str(exc))
        client.add(facts, metadata=metadata, infer=False)
        return False

    # ---- views for the CLI

    def status(self) -> dict:
        settings = self.settings()
        day, _ = core.local_day(self.clock(), settings.timezone)
        ledger = self.ledger.load()
        kinds: dict = {}
        for _name, item in self.spool.items():
            kinds[item.get("kind", "?")] = kinds.get(item.get("kind", "?"), 0) + 1
        mem0 = self._mem0_factory(settings)
        return {"profile": self.profile, "task": settings.task, "mem0_agent_id": settings.agent_for_mem0(self.profile),
                "vault_agent_id": settings.agent_for_vault(self.profile),
                "vault_dir_exists": Path(settings.vault_dir).is_dir(), "mem0_enabled": settings.mem0,
                "mem0_configured": bool(getattr(mem0, "ready", False)), "min_turns": settings.min_turns,
                "calls_today": core.calls_on(ledger, day), "max_per_day": settings.max_per_day,
                "sessions_tracked": len(ledger.get("sessions", {})), "spool": kinds}

    def verify(self, slug: str) -> dict:
        """Where did a distillation land: the vault note (by slug) and mem0 (search by slug)."""
        settings = self.settings()
        root = Path(settings.vault_dir) / settings.agent_for_vault(self.profile)
        notes = sorted(p.name for p in root.glob(f"*-{core.slugify(slug)}.md")) if root.is_dir() else []
        found: list = []
        error = ""
        try:
            for hit in self._mem0_factory(settings).list_all():
                text = str(hit.get("memory") or hit.get("text") or "")
                if (hit.get("metadata") or {}).get("session_note") == slug:
                    found.append({"id": hit.get("id"), "chars": len(text)})
        except Exception as exc:
            error = type(exc).__name__
        return {"slug": slug, "notes": notes, "mem0_hits": found, "mem0_error": error}
