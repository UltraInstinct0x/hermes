"""Offline synthetic intervention eval. No gateway, model, or mailbox is used."""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType

ROOT = Path(__file__).resolve().parent
NOW = 1791882000
HOUR = 3600


def load_package(name, path):
    package = ModuleType(name)
    package.__path__ = [str(path)]
    sys.modules[name] = package


def evaluate(fixtures=ROOT / "eval" / "wake-cases.jsonl"):
    load_package("_wake_harness", ROOT)
    load_package("_wake_companion", ROOT.parent / "hermes-bot-companion")
    from _wake_harness.receipts import Receipt, Receipts
    from _wake_harness.wake import Signal, WAKE_THRESHOLD, importance
    from _wake_companion import core

    totals, grouped = Counter(), defaultdict(Counter)
    reason_errors = []
    with TemporaryDirectory(prefix="harness-wake-eval-") as folder:
        for line in fixtures.read_text().splitlines():
            row = json.loads(line)
            source = row["signal"]["source"]
            facts = {k: v for k, v in row["signal"].items() if k != "text"}
            context = row["context"]
            score, reason = importance(Signal(**facts, related=bool(context["goal"] or context["board"])))
            got = "stay_quiet"
            if score >= WAKE_THRESHOLD:
                night = context.get("quiet_hours", False)
                now = NOW + (15 * HOUR if night else 0)
                idle = (8 if night else 3) * HOUR
                policy = core.Policy(enabled=True, timezone="Europe/Istanbul", max_daily_wakes=2)
                state = core.State(bound=True, bound_at=now - 24 * HOUR,
                                   nudges=context.get("unanswered", 2), last_nudge_ts=now - idle,
                                   wakes=[now - 90, now - 600] if context.get("budget_used") else [])
                act = core.Activity(last_activity_ts=now - (60 if context.get("recent_activity") else idle),
                                    busy=context.get("busy", False), busy_ts=now - 60)
                store = Receipts(Path(folder) / row["id"] / "receipts.sqlite3")
                ts = now - 300
                receipt = Receipt(source, "synthetic", row["id"], row["id"], reason, score, ts, now + HOUR)
                if context.get("duplicate"):
                    store.add(receipt)
                if not store.add(receipt):
                    reason = "duplicate"
                elif core.admit_event(state, policy, "external_chat", receipt.dedupe_key, ts):
                    decision = core.decide(policy, state, act, now)
                    got = "intervene" if decision.action == "wake" and decision.event_ids else "stay_quiet"
                    if decision.action != "wake":
                        reason = decision.reason
            expected = row["expected"]
            key = {("intervene", "intervene"): "tp", ("stay_quiet", "stay_quiet"): "tn",
                   ("stay_quiet", "intervene"): "fp", ("intervene", "stay_quiet"): "fn"}[expected, got]
            totals[key] += 1
            grouped[f"{source}/{row['reason']}"][key] += 1
            if reason != row["reason"]:
                reason_errors.append({"id": row["id"], "expected": row["reason"], "actual": reason})
    tp, tn, fp, fn = (totals[key] for key in ("tp", "tn", "fp", "fn"))
    return {
        "cases": tp + tn + fp + fn, "precision": tp / max(1, tp + fp),
        "recall": tp / max(1, tp + fn), "restraint": tn / max(1, tn + fp),
        "correct_interventions": tp, "false_wakes": fp, "missed_interventions": fn, "correct_silences": tn,
        "reason_mismatches": reason_errors,
        "per_class": {key: {label: counts[label] for label in ("tp", "tn", "fp", "fn")}
                      for key, counts in sorted(grouped.items())},
    }


def passes(result):
    return (result["cases"] >= 60 and result["precision"] >= 0.90 and result["recall"] >= 0.90
            and result["restraint"] >= 0.95 and not result["reason_mismatches"])


if __name__ == "__main__":
    result = evaluate()
    print(json.dumps(result, indent=2))
    sys.exit(0 if passes(result) else 1)
