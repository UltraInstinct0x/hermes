#!/usr/bin/env python3
"""mem0 gardener: LIST duplicate and stale memory candidates for the owner's review.

Read-only. It never deletes or edits anything; it prints a markdown report (or writes it with
--out) with memory ids and a short snippet so the owner can approve deletions by id.

The mem0 server caps GET /memories at 20 rows, so the corpus is enumerated as the union of
per-agent listings and threshold-0 searches for a set of broad probe queries. The report states
how many distinct memories it saw, so a partial view is visible.

Not scheduled or enabled anywhere. Run by hand:
    python3 mem0_gardener.py --out "/home/ubuntu/vault-write/MEM0-GARDENER-REPORT.md"
Config (host, api_key, user_id) comes from ~/.hermes/mem0.json; the key is never printed.
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path

import httpx

AGENTS = ("poke", "hermes", "clawd", "hermesbot", "skynet")
PROBES = ("preferences", "projects", "work", "people", "setup", "decisions", "rules", "health", "travel",
          "code", "voice", "telegram", "vault", "memory", "server", "agent", "owner", "schedule", "finance")


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9ğüşöçıİ ]+", "", text.lower()).strip()


def _snippet(text: str, width: int = 70) -> str:
    one = " ".join(text.split())
    return (one[:width] + "...") if len(one) > width else one


def _age_days(row: dict, now: datetime) -> float | None:
    raw = row.get("updated_at") or row.get("created_at")
    try:
        when = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (now - when).total_seconds() / 86400.0)


def collect(client: httpx.Client, host: str, user_id: str) -> dict[str, dict]:
    """Union of per-agent listings and broad threshold-0 searches, keyed by memory id."""
    seen: dict[str, dict] = {}

    def add(rows):
        for r in rows or []:
            if r.get("id") and r.get("memory"):
                seen[r["id"]] = r

    for agent in AGENTS + (None,):
        params = {"user_id": user_id, **({"agent_id": agent} if agent else {})}
        try:
            resp = client.get(f"{host}/memories", params=params)
            resp.raise_for_status()
            data = resp.json()
            add(data if isinstance(data, list) else data.get("results", []))
        except httpx.HTTPError:
            pass
    for q in PROBES:
        try:
            resp = client.post(f"{host}/search", json={"query": q, "filters": {"user_id": user_id},
                                                       "top_k": 1000, "threshold": 0})
            resp.raise_for_status()
            add(resp.json().get("results", []))
        except httpx.HTTPError:
            pass
    return seen


def find_duplicates(rows: list[dict], near: float = 0.88) -> list[tuple[dict, dict, float]]:
    """Pairs whose normalised text is identical or at least `near` similar (newest listed second)."""
    pairs = []
    ordered = sorted(rows, key=lambda r: r.get("created_at") or "")
    texts = [_norm(r["memory"]) for r in ordered]
    for i in range(len(ordered)):
        for j in range(i + 1, len(ordered)):
            a, b = texts[i], texts[j]
            if not a or not b:
                continue
            ratio = 1.0 if a == b else (SequenceMatcher(None, a, b).ratio() if abs(len(a) - len(b)) < 0.3 * max(len(a), len(b)) else 0)
            if ratio >= near:
                pairs.append((ordered[i], ordered[j], ratio))
    return pairs


def find_stale(rows: list[dict], now: datetime, older_than_days: float) -> list[tuple[dict, float]]:
    """Memories not updated for `older_than_days`. Candidates only; age is not proof of staleness."""
    out = []
    for r in rows:
        age = _age_days(r, now)
        if age is not None and age >= older_than_days:
            out.append((r, age))
    return sorted(out, key=lambda t: -t[1])


def render(rows: list[dict], dups, stale, older_than_days: float, now: datetime) -> str:
    agents = {}
    for r in rows:
        agents[r.get("agent_id", "?")] = agents.get(r.get("agent_id", "?"), 0) + 1
    lines = [
        "---", "title: mem0 gardener report", "tags: [memory, review]", "---", "",
        "# mem0 gardener report", "",
        f"Generated {now.strftime('%Y-%m-%d %H:%M UTC')} by mem0_gardener.py (read-only; nothing was deleted).",
        f"Distinct memories seen: {len(rows)} ({', '.join(f'{k}: {v}' for k, v in sorted(agents.items()))}).",
        "The server lists at most 20 rows per call, so this is a lower bound on the corpus.", "",
        f"## Duplicate candidates ({len(dups)})", "",
        "Reply with the ids to delete; the older of each pair is usually the one to drop.", "",
    ]
    for old, new, ratio in dups:
        lines.append(f"- {ratio:.2f} | older `{old['id'][:8]}` [{old.get('agent_id', '?')}] {_snippet(old['memory'])}"
                     f" | newer `{new['id'][:8]}` [{new.get('agent_id', '?')}] {_snippet(new['memory'])}")
    lines += ["", f"## Stale candidates (not updated for {int(older_than_days)}+ days, {len(stale)})", ""]
    for r, age in stale:
        lines.append(f"- `{r['id'][:8]}` [{r.get('agent_id', '?')}] {int(age)}d | {_snippet(r['memory'])}")
    lines += ["", "## Deleting (after approval)", "",
              "`DELETE {host}/memories/{memory_id}` with the X-API-Key header, one id at a time. "
              "Full ids: rerun with --full-ids.", ""]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config", default=str(Path.home() / ".hermes" / "mem0.json"))
    ap.add_argument("--stale-days", type=float, default=180)
    ap.add_argument("--near", type=float, default=0.88)
    ap.add_argument("--out")
    ap.add_argument("--full-ids", action="store_true")
    args = ap.parse_args()
    cfg = json.loads(Path(args.config).read_text())
    host = cfg["host"].rstrip("/")
    with httpx.Client(headers={"X-API-Key": cfg["api_key"]}, timeout=60) as client:
        rows = list(collect(client, host, cfg.get("user_id", "goku")).values())
    now = datetime.now(timezone.utc)
    report = render(rows, find_duplicates(rows, args.near), find_stale(rows, now, args.stale_days), args.stale_days, now)
    if args.full_ids:
        for r in rows:
            report = report.replace(f"`{r['id'][:8]}`", f"`{r['id']}`")
    if args.out:
        Path(args.out).write_text(report)
        print(f"wrote {args.out} ({len(rows)} memories seen)")
    else:
        print(report)


if __name__ == "__main__":
    main()
