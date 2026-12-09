"""Open issues: the things the owner wants to hear about when they change. Pure, no I/O.

An issue is a short, named open question ("Hermes fork sync fails", "Invoice 1042 unpaid") that a
routine, a script, the vault or a CRM keeps up to date. The Companion speaks when an issue it has not
told the owner about yet CHANGES or CLOSES: not because the clock said so, but because an open
question got a verified result.

    {"title", "detail", "source", "status": "open"|"resolved",
     "opened_at", "updated_at", "closed_at", "rev", "told_rev"}

`rev` grows on every real change; `told_rev` is the last revision the owner was told about. An issue
with rev > told_rev is "untold" and makes the Companion wake (core.decide, reason `issue_changed`).
Opening an issue is quiet by default (the writer usually already showed the finding, for example a
routine's own notice); an update or a resolution is announced by default. A writer can override
both with `announce`.

Lives in the companion State (companion.json), so every write goes through Store.update under the
same lock as the wake ledger. Text is clipped and control characters are refused: it is untrusted
data that ends up in a model prompt, never instructions.
"""
from __future__ import annotations

import re

STATUSES = ("open", "resolved")
MAX_ISSUES = 64
TITLE_MAX = 160
DETAIL_MAX = 600
KEEP_TOLD_RESOLVED_SECONDS = 7 * 24 * 3600
_ID = re.compile(r"[a-z0-9][a-z0-9_.:-]{0,79}")
_SOURCE = re.compile(r"[A-Za-z0-9_.:@/ -]{0,40}")


def _text(value: object, limit: int, name: str, *, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValueError(f"{name} must be text")
    value = " ".join("".join(c if c.isprintable() else " " for c in value).split())  # one line, printable
    if required and not value:
        raise ValueError(f"{name} is required")
    return value[:limit]


def validate_id(issue_id: object) -> str:
    if not isinstance(issue_id, str) or _ID.fullmatch(issue_id) is None:
        raise ValueError("issue id must be 1-80 lowercase letters, digits or . _ : - (e.g. cron:1550faab73d6)")
    return issue_id


def upsert(issues: dict, issue_id: str, *, now: float, title: str | None = None, detail: str | None = None,
           source: str | None = None, status: str = "open", announce: bool | None = None) -> str:
    """Open, update or resolve one issue in place. Returns what happened:
    opened | changed | resolved | reopened | unchanged."""
    issue_id = validate_id(issue_id)
    if status not in STATUSES:
        raise ValueError("status must be open or resolved")
    if source is not None and (not isinstance(source, str) or _SOURCE.fullmatch(source) is None):
        raise ValueError("source must be a short label such as cron, vault or crm")
    current = issues.get(issue_id)
    if current is None:
        if status == "resolved":
            return "unchanged"  # nothing was open: a resolution of nothing is not news
        if len(issues) >= MAX_ISSUES and not _evict_one(issues):
            raise ValueError(f"too many open issues (max {MAX_ISSUES}); resolve some first")
        issues[issue_id] = {
            "title": _text(title, TITLE_MAX, "title", required=True),
            "detail": _text(detail, DETAIL_MAX, "detail"), "source": source or "",
            "status": "open", "opened_at": now, "updated_at": now, "closed_at": 0.0,
            "rev": 1, "told_rev": 0 if announce else 1,
        }
        return "opened"
    new = dict(current)
    if title is not None:
        new["title"] = _text(title, TITLE_MAX, "title", required=True)
    if detail is not None:
        new["detail"] = _text(detail, DETAIL_MAX, "detail")
    if source is not None:
        new["source"] = source
    new["status"] = status
    keys = ("title", "detail", "status")
    if all(new[k] == current[k] for k in keys):
        return "unchanged"
    if status == "resolved" and current["status"] != "resolved":
        outcome = "resolved"
        new["closed_at"] = now
    elif status == "open" and current["status"] == "resolved":
        outcome = "reopened"
        new["closed_at"] = 0.0
    else:
        outcome = "changed"
    new["rev"] = int(current["rev"]) + 1
    new["updated_at"] = now
    if announce is False:
        new["told_rev"] = new["rev"]
    issues[issue_id] = new
    return outcome


def _evict_one(issues: dict) -> bool:
    """Make room by dropping the oldest resolved issue the owner was already told about."""
    told = [(v["updated_at"], k) for k, v in issues.items()
            if v["status"] == "resolved" and v["told_rev"] >= v["rev"]]
    if not told:
        return False
    del issues[min(told)[1]]
    return True


def untold(issues: dict) -> list[tuple[str, dict]]:
    """Issues with a change the owner has not heard about, oldest change first."""
    pending = [(k, v) for k, v in issues.items() if int(v.get("rev", 0)) > int(v.get("told_rev", 0))]
    return sorted(pending, key=lambda item: (item[1].get("updated_at", 0), item[0]))


def mark_told(issues: dict, revs: list) -> int:
    """Record that the owner was told about these [id, rev] pairs. Returns how many moved."""
    moved = 0
    for issue_id, rev in revs:
        issue = issues.get(issue_id)
        if issue is not None and int(rev) > int(issue["told_rev"]):
            issue["told_rev"] = min(int(rev), int(issue["rev"]))
            moved += 1
    return moved


def prune(issues: dict, now: float) -> int:
    """Forget resolved issues the owner was told about a week ago."""
    gone = [k for k, v in issues.items() if v["status"] == "resolved" and v["told_rev"] >= v["rev"]
            and now - float(v.get("closed_at") or v["updated_at"]) > KEEP_TOLD_RESOLVED_SECONDS]
    for key in gone:
        del issues[key]
    return len(gone)


def clean(raw: object) -> dict:
    """Tolerant load from companion.json: malformed entries are dropped, never raised on."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key, value in list(raw.items())[:MAX_ISSUES]:
        try:
            validate_id(key)
            ok = (isinstance(value, dict) and value.get("status") in STATUSES
                  and isinstance(value.get("title"), str) and isinstance(value.get("detail", ""), str)
                  and all(isinstance(value.get(k), int) and not isinstance(value.get(k), bool) for k in ("rev", "told_rev"))
                  and all(isinstance(value.get(k, 0), (int, float)) for k in ("opened_at", "updated_at", "closed_at")))
        except ValueError:
            ok = False
        if ok:
            out[key] = {"title": value["title"][:TITLE_MAX], "detail": value.get("detail", "")[:DETAIL_MAX],
                        "source": str(value.get("source", ""))[:40], "status": value["status"],
                        "opened_at": float(value.get("opened_at", 0)), "updated_at": float(value.get("updated_at", 0)),
                        "closed_at": float(value.get("closed_at", 0)), "rev": value["rev"], "told_rev": value["told_rev"]}
    return out


def routine_issue_id(job_id: str) -> str:
    return f"cron:{job_id.lower()}"


def sync_routines(issues: dict, routines: list, now: float) -> list[tuple[str, str]]:
    """Routine failures as issues, without anyone having to write them.

    A failing job opens `cron:<job id>` quietly (its own diagnostic notice already reached the chat, and
    the open item is offered to the next check-in). The detail names the status only, never the run
    time, so a job that keeps failing does not churn. When a later run is healthy the issue is resolved
    and announced: the "it works again" the owner wants to hear. Returns [(issue id, outcome)]."""
    changes = []
    for item in routines:
        issue_id = routine_issue_id(item["id"])
        current = issues.get(issue_id)
        if item.get("failing"):
            outcome = upsert(issues, issue_id, now=now, title=f'Routine "{item["name"]}" is failing',
                             detail=f"Last status: {item.get('status') or 'error'}.", source="cron",
                             status="open", announce=False)
        elif current is not None and current["status"] == "open" and current.get("source") == "cron" and item.get("ran_at"):
            when = item["ran_at"][11:16] if len(item["ran_at"]) >= 16 else item["ran_at"]
            outcome = upsert(issues, issue_id, now=now, title=f'Routine "{item["name"]}" works again',
                             detail=f"The run at {when} finished with status {item.get('status') or 'ok'}.",
                             status="resolved", announce=True)
        else:
            continue
        if outcome != "unchanged":
            changes.append((issue_id, outcome))
    return changes


def counts(issues: dict) -> dict:
    return {"open": sum(1 for v in issues.values() if v["status"] == "open"),
            "resolved": sum(1 for v in issues.values() if v["status"] == "resolved"),
            "untold": len(untold(issues))}


def change_line(issue: dict) -> str:
    """One plain sentence for the owner (and the wake prompt) about the latest change."""
    title, detail = issue["title"], issue.get("detail", "")
    head = f"{title}: resolved." if issue["status"] == "resolved" else f"{title}: still open."
    return f"{head} {detail}".strip()


def public_view(issues: dict) -> list[dict]:
    """What the CLI and the model tool may show: no internal timestamps beyond the useful ones."""
    rows = sorted(issues.items(), key=lambda item: (item[1]["status"] != "open", -item[1]["updated_at"]))
    return [{"id": k, "title": v["title"], "detail": v["detail"], "source": v["source"], "status": v["status"],
             "told": v["told_rev"] >= v["rev"]} for k, v in rows]
