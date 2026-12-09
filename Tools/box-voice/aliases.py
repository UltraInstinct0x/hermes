#!/usr/bin/env python3
"""Transcript alias table for the box-voice STT provider: engine, validator, loader. Standard library only.

The recognizer spells words the way they sound in Turkish ("cat sayfasini ac" for "chat sayfasini
ac"). Hotwords cannot fix that; a small reviewed table applied to the FINAL transcript can. The
table is data (``data/aliases.json``, deployed to ``~/turkish-stt/aliases.json``) so that ONE copy on
the box serves every client. ``src/features/voice-engine/transcript-aliases.ts`` implements the same
algorithm for clients whose engine does not go through the box; both are held together by the shared
vectors in ``tests/alias-vectors.json``.

Rule kinds
  contextual  a word in ``from`` is replaced only when the word right after it is in ``before``
              (an ordinary "cat" or "fed" in a sentence is never touched)
  phrase      a phrase in ``from`` is replaced wherever it appears as whole words

Safety properties, enforced by :func:`validate_table` (a table that fails is never served or applied):
  * the table is IDEMPOTENT: applying it to its own output changes nothing, so a correction that is
    applied twice (server and client) cannot compound;
  * every rule carries ``examples`` (in -> out) and ``negatives`` (must stay untouched) that are run
    as tests every time the table is loaded.

CLI:  python3 aliases.py validate [table.json]      exit 0 = valid
      python3 aliases.py apply "cat sayfasini ac" [table.json]
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger(__name__)

SCHEMA = 1
MAX_RULES = 500
MAX_LIST = 200
MAX_TEXT = 120
RULE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
KINDS = ("contextual", "phrase")

_DIACRITICS = {"ç": "c", "ğ": "g", "ı": "i", "ö": "o", "ş": "s", "ü": "u", "’": "'", "‘": "'"}


# --------------------------------------------------------------------------- engine


def fold(text: str) -> str:
    """Lower case, Turkish diacritics and typographic apostrophes folded, ONE character for one so indexes line up."""
    out = []
    for ch in text:
        if ch in ("İ", "I"):
            lower = "i"
        else:
            low = ch.lower()
            lower = low if len(low) == 1 else ch
        out.append(_DIACRITICS.get(lower, lower))
    return "".join(out)


@dataclass
class AliasChange:
    rule: str
    from_text: str
    to: str

    def as_dict(self) -> dict[str, str]:
        return {"rule": self.rule, "from": self.from_text, "to": self.to}


@dataclass
class AliasResult:
    text: str
    corrected: bool
    changes: list[AliasChange] = field(default_factory=list)

    @property
    def rules(self) -> list[str]:
        seen: list[str] = []
        for c in self.changes:
            if c.rule not in seen:
                seen.append(c.rule)
        return seen


def _apply_phrase(text: str, rule: dict, changes: list[AliasChange]) -> str:
    folded = fold(text)
    phrases = sorted((fold(p) for p in rule["from"]), key=len, reverse=True)
    pattern = "|".join(re.escape(p).replace("\\ ", r"\s+").replace(" ", r"\s+") for p in phrases)
    rx = re.compile(rf"(?<![a-z0-9])(?:{pattern})(?![a-z0-9])")
    out, last = [], 0
    for m in rx.finditer(folded):
        start = m.start()
        original = text[start:m.end()]
        out.append(text[last:start])
        if original == rule["to"]:
            out.append(original)
        else:
            out.append(rule["to"])
            changes.append(AliasChange(rule["id"], original, rule["to"]))
        last = m.end()
    out.append(text[last:])
    return "".join(out)


_EDGE_RE = re.compile(r"^[^a-z0-9']+|[^a-z0-9']+$")
_WORD_RE = re.compile(r"(?:[^\W_]|')+")


def _core(token: str) -> str:
    return _EDGE_RE.sub("", fold(token))


def _apply_contextual(text: str, rule: dict, changes: list[AliasChange]) -> str:
    tokens = list(re.finditer(r"\S+", text))
    out, last = [], 0
    for i, m in enumerate(tokens):
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        if nxt is None or _core(m.group(0)) not in rule["from"] or _core(nxt.group(0)) not in rule["before"]:
            continue
        word = _WORD_RE.search(m.group(0))
        if not word:
            continue
        word_start = m.start() + word.start()
        out.append(text[last:word_start] + rule["to"])
        last = m.start() + word.end()
        changes.append(AliasChange(rule["id"], word.group(0), rule["to"]))
    out.append(text[last:])
    return "".join(out)


def apply_aliases(text: str, rules: list[dict]) -> AliasResult:
    """Apply the table. Pure; ``corrected`` is true only when something really changed."""
    changes: list[AliasChange] = []
    out = str(text or "")
    for rule in rules:
        out = _apply_phrase(out, rule, changes) if rule["kind"] == "phrase" else _apply_contextual(out, rule, changes)
    return AliasResult(out, bool(changes), changes)


# --------------------------------------------------------------------------- validation


def _is_plain(s: str) -> bool:
    """Rules are written folded: lower case ASCII, no diacritics (the matcher folds the transcript, not the rule)."""
    return bool(s) and len(s) <= MAX_TEXT and fold(s) == s and s.isascii() and s == s.strip() and "  " not in s


def _str_list(rule: dict, key: str, errs: list[str], rid: str, folded: bool) -> list[str]:
    value = rule.get(key)
    if not isinstance(value, list) or not value or len(value) > MAX_LIST or not all(isinstance(v, str) for v in value):
        errs.append(f"{rid}: `{key}` must be a non-empty list of strings (max {MAX_LIST})")
        return []
    if folded:
        for v in value:
            if not _is_plain(v):
                errs.append(f"{rid}: `{key}` entry {v!r} must be lower case ASCII without diacritics or stray spaces")
    return value


def validate_table(table: Any) -> list[str]:
    """Structure, safety and self-tests. Empty list = valid."""
    errs: list[str] = []
    if not isinstance(table, dict):
        return ["the table must be a JSON object"]
    if table.get("schema") != SCHEMA:
        errs.append(f"`schema` must be {SCHEMA}")
    if not isinstance(table.get("version"), str) or not table["version"].strip():
        errs.append("`version` must be a non-empty string")
    rules = table.get("rules")
    if not isinstance(rules, list) or len(rules) > MAX_RULES:
        return errs + [f"`rules` must be a list of at most {MAX_RULES} rules"]
    seen_ids: set[str] = set()
    usable: list[dict] = []
    for idx, rule in enumerate(rules):
        rid = rule.get("id") if isinstance(rule, dict) else None
        label = rid if isinstance(rid, str) else f"rules[{idx}]"
        before = len(errs)
        if not isinstance(rule, dict):
            errs.append(f"{label}: a rule must be an object")
            continue
        if not isinstance(rid, str) or not RULE_ID_RE.match(rid):
            errs.append(f"{label}: `id` must be kebab-case (a-z, 0-9, -)")
        elif rid in seen_ids:
            errs.append(f"{label}: duplicate id")
        else:
            seen_ids.add(rid)
        kind = rule.get("kind")
        if kind not in KINDS:
            errs.append(f"{label}: `kind` must be one of {KINDS}")
        sources = _str_list(rule, "from", errs, label, folded=True)
        if not isinstance(rule.get("to"), str) or not rule["to"].strip() or len(rule["to"]) > MAX_TEXT:
            errs.append(f"{label}: `to` must be a non-empty string")
        if kind == "contextual":
            if any(" " in s for s in sources):
                errs.append(f"{label}: contextual `from` entries must be single words")
            _str_list(rule, "before", errs, label, folded=True)
        elif "before" in rule:
            errs.append(f"{label}: only contextual rules have `before`")
        for key in ("examples", "negatives"):
            if not isinstance(rule.get(key), list) or not rule[key]:
                errs.append(f"{label}: `{key}` is required (at least one) so the rule is tested on every load")
        if len(errs) == before:
            usable.append(rule)
    if errs:
        return errs
    # idempotence: the table must not re-fire on its own output
    for rule in usable:
        again = apply_aliases(rule["to"], usable)
        if again.corrected:
            errs.append(f"{rule['id']}: its `to` {rule['to']!r} is matched again by rule(s) {again.rules}; the table would not be idempotent")
    # self-tests
    for rule in usable:
        for ex in rule["examples"]:
            if not (isinstance(ex, dict) and isinstance(ex.get("in"), str) and isinstance(ex.get("out"), str)):
                errs.append(f"{rule['id']}: each example needs string `in` and `out`")
                continue
            got = apply_aliases(ex["in"], usable).text
            if got != ex["out"]:
                errs.append(f"{rule['id']}: example {ex['in']!r} gave {got!r}, expected {ex['out']!r}")
            if apply_aliases(got, usable).corrected:
                errs.append(f"{rule['id']}: example {ex['in']!r} is not stable when applied twice")
        for neg in rule["negatives"]:
            if not isinstance(neg, str):
                errs.append(f"{rule['id']}: negatives must be strings")
                continue
            got = apply_aliases(neg, usable)
            if got.corrected:
                errs.append(f"{rule['id']}: negative {neg!r} was changed to {got.text!r} by {got.rules}")
    return errs


# --------------------------------------------------------------------------- loading


def default_table_path() -> Path:
    env = os.environ.get("BOX_VOICE_ALIASES")
    return Path(env).expanduser() if env else Path.home() / "turkish-stt" / "aliases.json"


@dataclass(frozen=True)
class AliasTable:
    version: str
    rules: tuple[dict, ...]
    etag: str
    raw: bytes

    def apply(self, text: str) -> AliasResult:
        return apply_aliases(text, list(self.rules))

    def public(self) -> dict:
        """The JSON a client downloads (the file as written, plus its etag)."""
        doc = json.loads(self.raw)
        doc["etag"] = self.etag
        return doc


def parse_table(raw: bytes) -> tuple[Optional[AliasTable], list[str]]:
    try:
        doc = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        return None, [f"not valid JSON: {exc}"]
    errs = validate_table(doc)
    if errs:
        return None, errs
    etag = hashlib.sha256(raw).hexdigest()[:16]
    return AliasTable(doc["version"], tuple(doc["rules"]), etag, raw), []


class TableSource:
    """The table on disk, reloaded when the file changes. A bad edit keeps the last good table and logs why;
    a missing file means no aliasing (the transcript passes through untouched), never an error for the caller."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._stamp: Optional[tuple[int, int]] = None
        self._table: Optional[AliasTable] = None

    @property
    def path(self) -> Path:
        return self._path or default_table_path()

    def current(self) -> Optional[AliasTable]:
        path = self.path
        try:
            st = path.stat()
        except OSError:
            return self._table
        stamp = (st.st_mtime_ns, st.st_size)
        with self._lock:
            if stamp == self._stamp:
                return self._table
            self._stamp = stamp
            try:
                table, errs = parse_table(path.read_bytes())
            except OSError as exc:
                table, errs = None, [str(exc)]
            if table is None:
                log.warning("alias table %s rejected, keeping %s: %s", path, self._table.version if self._table else "none", "; ".join(errs[:5]))
            else:
                log.info("alias table %s loaded: version %s, %d rules", path, table.version, len(table.rules))
                self._table = table
            return self._table


# --------------------------------------------------------------------------- provider glue

#: appended to the provider name when the table ran, so a client can tell even where the gateway forwards
#: only ``transcript`` and ``provider`` (see README, "How a client learns a correction happened")
PROVIDER_MARK = "+alias"


def finalize_with_aliases(result: dict, source: TableSource, provider: str) -> dict:
    """Apply the table to a FINAL provider result. Raw text stays in ``raw_transcript``; the table that ran
    is named, so clients never apply a table a second time. Failed or empty results pass through."""
    if not result.get("success") or not str(result.get("transcript") or "").strip():
        return result
    table = source.current()
    if table is None:
        return result
    raw = str(result["transcript"])
    fixed = table.apply(raw)
    out = dict(result)
    out["raw_transcript"] = raw
    out["transcript"] = fixed.text
    out["aliased"] = fixed.corrected
    out["alias_rules"] = fixed.rules
    out["alias_table"] = table.version
    out["provider"] = provider + PROVIDER_MARK + "(" + table.version + ")" + (":" + ",".join(fixed.rules) if fixed.rules else "")
    return out


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "validate":
        path = Path(argv[2]) if len(argv) > 2 else default_table_path()
        table, errs = parse_table(path.read_bytes())
        if table is None:
            print(f"INVALID {path}", file=sys.stderr)
            for e in errs:
                print(f"  - {e}", file=sys.stderr)
            return 1
        print(f"OK {path}: version {table.version}, {len(table.rules)} rules, etag {table.etag}")
        return 0
    if len(argv) >= 3 and argv[1] == "apply":
        path = Path(argv[3]) if len(argv) > 3 else default_table_path()
        table, errs = parse_table(path.read_bytes())
        if table is None:
            print("INVALID table: " + "; ".join(errs), file=sys.stderr)
            return 1
        res = table.apply(argv[2])
        print(json.dumps({"text": res.text, "corrected": res.corrected, "changes": [c.as_dict() for c in res.changes]}, ensure_ascii=False))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
