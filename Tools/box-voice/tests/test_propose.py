"""The growth-path script: proposes, never applies."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import aliases  # noqa: E402
import propose_aliases as pa  # noqa: E402

TABLE_PATH = ROOT / "data" / "aliases.json"
TABLE, _ = aliases.parse_table(TABLE_PATH.read_bytes())

PAIRS = [
    # an unknown contextual mishear, twice, plus a sentence where the same word is meant as written
    ("memo dosyasini ac", "mem0 dosyasini ac"),
    ("memo dosyasini kapat", "mem0 dosyasini kapat"),
    ("memo defterine yaz", "memo defterine yaz"),
    # an unknown multi word mishear, twice
    ("kolay kod dosyasini ac", "claude code dosyasini ac"),
    ("kolay kod nedir", "claude code nedir"),
    # seen once only
    ("hermis ile konus", "hermes ile konus"),
    # already fixed by the shipped table
    ("cat sayfasini ac", "chat sayfasini ac"),
]


class Proposals(unittest.TestCase):
    def report(self, **kw):
        return pa.propose(PAIRS, TABLE, **kw)

    def test_counts_pairs_the_table_already_fixes(self) -> None:
        r = self.report()
        self.assertEqual(r["pairs"], 7)
        self.assertEqual(r["already_fixed"], 1)

    def test_contextual_rule_for_a_word_with_a_collision(self) -> None:
        by_from = {e["from"]: e for e in self.report()["proposals"]}
        e = by_from["memo"]
        self.assertEqual(e["rule"]["kind"], "contextual")
        self.assertEqual(e["rule"]["to"], "mem0")
        self.assertEqual(sorted(e["rule"]["before"]), ["dosyasini"])
        self.assertEqual(e["collisions"], ["memo defterine yaz"])
        self.assertEqual(e["validation"], "ok")

    def test_phrase_rule_for_a_multiword_mishear(self) -> None:
        by_from = {e["from"]: e for e in self.report()["proposals"]}
        self.assertEqual(by_from["kolay kod"]["rule"]["kind"], "phrase")
        self.assertEqual(by_from["kolay kod"]["rule"]["to"], "claude code")

    def test_a_single_observation_is_not_proposed(self) -> None:
        r = self.report()
        self.assertNotIn("hermis", {e["from"] for e in r["proposals"]})
        self.assertIn("hermis", {e["from"] for e in r["needs_more_data"]})
        self.assertIn("hermis", {e["from"] for e in self.report(min_count=1)["proposals"]})

    def test_the_proposed_rules_still_leave_the_owner_negatives_alone(self) -> None:
        # adding every proposal to the table keeps it valid and keeps the negatives untouched
        r = self.report()
        doc = json.loads(TABLE_PATH.read_text(encoding="utf-8"))
        doc["rules"] += [e["rule"] for e in r["proposals"]]
        self.assertEqual(aliases.validate_table(doc), [])
        for text in ("my cat is sleeping", "fed faiz oranini", "cad cizimini gonder", "memo defterine yaz"):
            self.assertFalse(aliases.apply_aliases(text, doc["rules"]).corrected, text)

    def test_hotword_suggestions_only_for_new_words(self) -> None:
        r = pa.propose(PAIRS, TABLE, hotwords={"mem0"})
        self.assertIn("claude", r["hotword_suggestions"])
        self.assertNotIn("mem0", r["hotword_suggestions"])

    def test_reads_tsv_and_jsonl(self) -> None:
        self.assertEqual(pa.read_pairs(["a b\tc d", '{"raw": "x", "corrected": "y"}', "", "# note"]), [("a b", "c d"), ("x", "y")])


class CommandLine(unittest.TestCase):
    def test_never_touches_the_table(self) -> None:
        before = TABLE_PATH.read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            pairs = Path(tmp) / "pairs.tsv"
            pairs.write_text("\n".join(f"{a}\t{b}" for a, b in PAIRS), encoding="utf-8")
            out = Path(tmp) / "proposal.json"
            res = subprocess.run([sys.executable, str(ROOT / "tools" / "propose_aliases.py"), str(pairs), "--json", str(out)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("Nothing was applied", res.stdout)
            self.assertTrue(json.loads(out.read_text(encoding="utf-8"))["proposals"])
        self.assertEqual(TABLE_PATH.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
