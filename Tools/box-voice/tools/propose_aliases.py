#!/usr/bin/env python3
"""Propose new alias rules (and hotwords) from pairs of (what the recognizer heard, what was meant).

This is the GROWTH PATH of the alias table. It reads pairs, aligns them word by word, and writes a
REVIEWABLE proposal. It never edits the table, never restarts anything and makes no model call.
A person reads the proposal, copies the entries worth keeping into ``data/aliases.json`` (renaming
the ids, adding real negatives), runs ``python3 aliases.py validate``, and deploys.

Input (one pair per line, UTF-8), either
  TSV:    raw<TAB>meant
  JSONL:  {"raw": "...", "meant": "..."}        ("corrected" is accepted for "meant")
``raw`` is what the recognizer produced (the gateway final carries it as ``raw_transcript``);
``meant`` is what the person actually said, e.g. the prompt after they fixed it.

What it does
  1. a pair the table ALREADY fixes is counted and skipped (nothing to learn);
  2. the rest are aligned on folded words; a stretch of up to 3 raw words replaced by up to 3 words is a candidate;
  3. a candidate is counted over all pairs and checked for COLLISIONS: raw lines where the same words
     occur and were meant as they are. A single word with collisions can only become a contextual rule
     (it needs a following word); one without any following word is listed as "needs more data";
  4. each proposed rule is validated together with the current table (idempotence, own negatives);
  5. words in ``meant`` that are not in the hotword list are suggested as hotwords.

Usage
  python3 propose_aliases.py pairs.tsv [--table ../data/aliases.json] [--hotwords ~/turkish-stt/hotwords.txt]
                                       [--min-count 2] [--json proposal.json]
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Iterable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import aliases  # noqa: E402

MAX_SPAN = 3
_EDGE = re.compile(r"^[^a-z0-9']+|[^a-z0-9']+$")


def read_pairs(lines: Iterable[str]) -> list[tuple[str, str]]:
    pairs = []
    for line in lines:
        line = line.rstrip("\n")
        if not line.strip() or line.startswith("#"):
            continue
        if line.lstrip().startswith("{"):
            obj = json.loads(line)
            raw, meant = obj.get("raw"), obj.get("meant", obj.get("corrected"))
        else:
            raw, _, meant = line.partition("\t")
        if raw and meant:
            pairs.append((raw.strip(), meant.strip()))
    return pairs


def _tokens(text: str) -> list[tuple[str, str]]:
    """(folded core, original word) per whitespace token; tokens with no letters are dropped."""
    out = []
    for tok in text.split():
        core = _EDGE.sub("", aliases.fold(tok))
        if core:
            out.append((core, re.sub(r"^[^\w']+|[^\w']+$", "", tok)))
    return out


def candidates_of(raw: str, meant: str) -> list[dict]:
    """Replacement stretches of one pair: {from, to, next} (from/next folded, to as written)."""
    a, b = _tokens(raw), _tokens(meant)
    sm = difflib.SequenceMatcher(a=[t[0] for t in a], b=[t[0] for t in b], autojunk=False)
    found = []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op != "replace" or i2 - i1 > MAX_SPAN or j2 - j1 > MAX_SPAN:
            continue
        found.append({
            "from": " ".join(t[0] for t in a[i1:i2]),
            "to": " ".join(t[1] for t in b[j1:j2]),
            "next": a[i2][0] if i2 < len(a) else None,
        })
    return found


def kept_as_written(raw: str, meant: str, phrase: list[str]) -> bool:
    """The words of `phrase` occur in `raw` inside a stretch the person kept unchanged (a collision)."""
    a, b = _tokens(raw), _tokens(meant)
    folded = [t[0] for t in a]
    sm = difflib.SequenceMatcher(a=folded, b=[t[0] for t in b], autojunk=False)
    n = len(phrase)
    for op, i1, i2, _j1, _j2 in sm.get_opcodes():
        if op == "equal" and any(folded[i:i + n] == phrase for i in range(i1, i2 - n + 1)):
            return True
    return False


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", aliases.fold(text)).strip("-")[:40] or "x"


def propose(pairs: list[tuple[str, str]], table: Optional[aliases.AliasTable], min_count: int = 2,
            hotwords: Optional[set[str]] = None) -> dict:
    rules = list(table.rules) if table else []
    covered, open_pairs = [], []
    for raw, meant in pairs:
        fixed = aliases.apply_aliases(raw, rules)
        same = [t[0] for t in _tokens(fixed.text)] == [t[0] for t in _tokens(meant)]
        (covered if same and fixed.corrected else open_pairs).append((raw, meant, fixed.rules))

    stats: dict[tuple[str, str], dict] = defaultdict(lambda: {"count": 0, "next": Counter(), "examples": []})
    for raw, meant, _ in open_pairs:
        for c in candidates_of(raw, meant):
            s = stats[(c["from"], c["to"])]
            s["count"] += 1
            s["next"][c["next"]] += 1
            if len(s["examples"]) < 3:
                s["examples"].append({"raw": raw, "meant": meant})

    proposals, needs_data = [], []
    for (src, dst), s in sorted(stats.items(), key=lambda kv: (-kv[1]["count"], kv[0])):
        phrase = src.split()
        # raw lines where these words were meant as written: the rule would damage them
        kept = [raw for raw, meant in pairs if kept_as_written(raw, meant, phrase)]
        entry = {"from": src, "to": dst, "count": s["count"], "collisions": kept, "examples": s["examples"]}
        multi = len(phrase) > 1
        nexts = sorted(w for w in s["next"] if w)
        if s["count"] < min_count:
            entry["why"] = f"seen {s['count']}x (min {min_count})"
            needs_data.append(entry)
            continue
        if multi and not kept:
            rule = {"id": f"auto-{_slug(dst)}", "kind": "phrase", "from": [src], "to": dst}
        elif not multi and nexts:
            rule = {"id": f"auto-{_slug(src)}-{_slug(dst)}", "kind": "contextual", "from": [src], "to": dst, "before": nexts}
        else:
            entry["why"] = "a single word with no following word is too risky" if not multi else "the same words are also meant as written elsewhere"
            needs_data.append(entry)
            continue
        rule["note"] = f"PROPOSED from {s['count']} pairs; rename the id, check the negatives."
        rule["examples"] = [{"in": e["raw"], "out": e["meant"]} for e in s["examples"]][:2]
        # keep an example only if the rule alone reproduces it (a pair with several errors cannot)
        rule["examples"] = [e for e in rule["examples"] if aliases.apply_aliases(e["in"], [{**rule, "examples": [], "negatives": []}]).text == e["out"]] or rule["examples"][:1]
        rule["negatives"] = kept[:3] or ["TODO add a sentence that must stay untouched"]
        entry["rule"] = rule
        proposals.append(entry)

    # validate every proposal against the current table, one at a time
    for entry in proposals:
        doc = {"schema": aliases.SCHEMA, "version": "proposal", "rules": [*rules, entry["rule"]]}
        entry["validation"] = aliases.validate_table(doc) or "ok"

    suggested = []
    if hotwords is not None:
        wanted = Counter(w for _, meant, _ in open_pairs for w in (t[0] for t in _tokens(meant)) if len(w) >= 4)
        replaced = {aliases.fold(w) for e in proposals for w in e["to"].split()}
        suggested = sorted(w for w in replaced if w not in hotwords and wanted.get(w))
    return {
        "pairs": len(pairs),
        "already_fixed": len(covered),
        "open": len(open_pairs),
        "proposals": proposals,
        "needs_more_data": needs_data,
        "hotword_suggestions": suggested,
    }


def render(report: dict) -> str:
    out = [f"{report['pairs']} pairs: {report['already_fixed']} already fixed by the table, {report['open']} open.", ""]
    if not report["proposals"]:
        out.append("No rule proposals.")
    for e in report["proposals"]:
        r = e["rule"]
        out += [f"PROPOSE {r['kind']} rule {r['id']}  ({e['count']}x, {len(e['collisions'])} collisions, validation: {e['validation']})",
                f"  {r['from']} -> {r['to']!r}" + (f"  before {r['before']}" if "before" in r else ""),
                *[f"  e.g. {x['in']!r} -> {x['out']!r}" for x in r["examples"]], ""]
    if report["needs_more_data"]:
        out.append("NEEDS MORE DATA")
        out += [f"  {e['from']!r} -> {e['to']!r}: {e['why']}" for e in report["needs_more_data"]]
        out.append("")
    if report["hotword_suggestions"]:
        out += ["HOTWORD SUGGESTIONS (not in the hotword list): " + ", ".join(report["hotword_suggestions"]), ""]
    out.append("Nothing was applied. Copy what you accept into data/aliases.json, then: python3 aliases.py validate data/aliases.json")
    return "\n".join(out)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pairs", type=Path)
    ap.add_argument("--table", type=Path, default=Path(__file__).resolve().parent.parent / "data" / "aliases.json")
    ap.add_argument("--hotwords", type=Path, default=None)
    ap.add_argument("--min-count", type=int, default=2)
    ap.add_argument("--json", type=Path, default=None, help="also write the machine-readable proposal here")
    args = ap.parse_args(argv[1:])
    table = None
    if args.table.exists():
        table, errs = aliases.parse_table(args.table.read_bytes())
        if table is None:
            print("the current table is invalid: " + "; ".join(errs), file=sys.stderr)
            return 1
    hot = None
    if args.hotwords:
        hot = {aliases.fold(line.split(":")[0].strip()) for line in args.hotwords.read_text(encoding="utf-8").splitlines() if line.strip()}
    pairs = read_pairs(args.pairs.read_text(encoding="utf-8").splitlines())
    report = propose(pairs, table, args.min_count, hot)
    print(render(report))
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
