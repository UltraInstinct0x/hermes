"""Alias engine, validator and loader. Run: python3 -m unittest discover -s Tools/box-voice/tests -v"""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import aliases  # noqa: E402

TABLE_PATH = HERE.parent / "data" / "aliases.json"
TABLE_VERSION = json.loads(TABLE_PATH.read_text(encoding="utf-8"))["version"]
VECTORS = json.loads((HERE / "alias-vectors.json").read_text(encoding="utf-8"))["cases"]


def shipped() -> aliases.AliasTable:
    table, errs = aliases.parse_table(TABLE_PATH.read_bytes())
    assert table is not None, errs
    return table


def rule(**over) -> dict:
    base = {
        "id": "demo", "kind": "phrase", "from": ["foo bar"], "to": "foobar",
        "examples": [{"in": "foo bar", "out": "foobar"}], "negatives": ["foo baz"],
    }
    base.update(over)
    return base


def doc(*rules: dict, **over) -> dict:
    d = {"schema": 1, "version": "t1", "rules": list(rules)}
    d.update(over)
    return d


class ShippedTable(unittest.TestCase):
    def test_validates(self) -> None:
        self.assertEqual(aliases.validate_table(json.loads(TABLE_PATH.read_text(encoding="utf-8"))), [])

    def test_shared_vectors(self) -> None:
        table = shipped()
        for case in VECTORS:
            with self.subTest(case["in"]):
                res = table.apply(case["in"])
                self.assertEqual(res.text, case["out"])
                self.assertEqual([c.rule for c in res.changes], case["rules"])
                self.assertEqual(res.corrected, bool(case["rules"]))

    def test_editor_schema_file_is_valid_json_and_names_the_same_kinds(self) -> None:
        schema = json.loads((TABLE_PATH.parent / "aliases.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(schema["$defs"]["rule"]["properties"]["kind"]["enum"], list(aliases.KINDS))
        self.assertEqual(schema["properties"]["rules"]["maxItems"], aliases.MAX_RULES)

    def test_owner_negatives_stay_untouched(self) -> None:
        table = shipped()
        for text in ("my cat is sleeping", "fed faiz oranini", "cad cizimini gonder"):
            self.assertEqual(table.apply(text).text, text)

    def test_idempotent_on_every_vector(self) -> None:
        table = shipped()
        for case in VECTORS:
            with self.subTest(case["in"]):
                self.assertFalse(table.apply(table.apply(case["in"]).text).corrected)


class Validator(unittest.TestCase):
    def errs(self, d) -> str:
        return " | ".join(aliases.validate_table(d))

    def test_minimal_valid(self) -> None:
        self.assertEqual(aliases.validate_table(doc(rule())), [])

    def test_wrong_schema_and_missing_version(self) -> None:
        self.assertIn("schema", self.errs(doc(rule(), schema=2)))
        self.assertIn("version", self.errs(doc(rule(), version="")))

    def test_not_an_object(self) -> None:
        self.assertTrue(aliases.validate_table([]))
        self.assertTrue(aliases.validate_table(None))

    def test_duplicate_and_bad_ids(self) -> None:
        self.assertIn("duplicate", self.errs(doc(rule(), rule())))
        self.assertIn("kebab", self.errs(doc(rule(id="Bad Id"))))

    def test_unknown_kind(self) -> None:
        self.assertIn("kind", self.errs(doc(rule(kind="regex"))))

    def test_from_must_be_folded_ascii(self) -> None:
        self.assertIn("lower case ASCII", self.errs(doc(rule(**{"from": ["Süper bar"]}))))
        self.assertIn("lower case ASCII", self.errs(doc(rule(**{"from": ["foo  bar"]}))))

    def test_contextual_needs_before_and_single_words(self) -> None:
        ctx = rule(kind="contextual", **{"from": ["cat"]}, to="chat", examples=[{"in": "cat ac", "out": "chat ac"}], negatives=["my cat is"])
        self.assertIn("before", self.errs(doc(ctx)))
        ctx["before"] = ["ac"]
        self.assertEqual(aliases.validate_table(doc(ctx)), [])
        multi = copy.deepcopy(ctx)
        multi["from"] = ["cat dog"]
        self.assertIn("single words", self.errs(doc(multi)))

    def test_phrase_cannot_have_before(self) -> None:
        self.assertIn("only contextual", self.errs(doc(rule(before=["x"]))))

    def test_examples_and_negatives_are_required(self) -> None:
        self.assertIn("examples", self.errs(doc(rule(examples=[]))))
        self.assertIn("negatives", self.errs(doc(rule(negatives=[]))))

    def test_failing_example_is_rejected(self) -> None:
        self.assertIn("expected", self.errs(doc(rule(examples=[{"in": "foo bar", "out": "WRONG"}]))))

    def test_negative_that_changes_is_rejected(self) -> None:
        self.assertIn("negative", self.errs(doc(rule(negatives=["a foo bar b"]))))

    def test_non_idempotent_table_is_rejected(self) -> None:
        a = rule(id="a", **{"from": ["alpha"]}, to="beta", examples=[{"in": "alpha", "out": "beta"}], negatives=["gamma"])
        b = rule(id="b", **{"from": ["beta"]}, to="gamma", examples=[{"in": "beta", "out": "gamma"}], negatives=["delta"])
        self.assertIn("idempotent", self.errs(doc(a, b)))

    def test_too_many_rules(self) -> None:
        many = [rule(id=f"r{i}", **{"from": [f"word{i}"]}, to=f"w{i}x", examples=[{"in": f"word{i}", "out": f"w{i}x"}], negatives=["zzz"]) for i in range(aliases.MAX_RULES + 1)]
        self.assertIn("at most", self.errs(doc(*many)))


class EngineEdges(unittest.TestCase):
    def test_a_phrase_already_correct_is_not_reported(self) -> None:
        table, _ = aliases.parse_table(json.dumps(doc(rule(**{"from": ["foobar"]}, examples=[{"in": "foobar", "out": "foobar"}]))).encode())
        self.assertIsNotNone(table)
        self.assertFalse(table.apply("foobar").corrected)

    def test_longest_phrase_wins(self) -> None:
        r = rule(**{"from": ["a b", "a b c"]}, to="X", examples=[{"in": "a b c", "out": "X"}], negatives=["a bc"])
        self.assertEqual(aliases.apply_aliases("a b c d", [r]).text, "X d")

    def test_fold_keeps_length_for_dotted_capital_i(self) -> None:
        text = "İSTANBUL Iğdır"
        self.assertEqual(len(aliases.fold(text)), len(text))


class Loader(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "aliases.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write(self, text: str) -> None:
        self.path.write_text(text, encoding="utf-8")
        # force a distinct (mtime, size) stamp on coarse filesystems
        t = time.time() + getattr(self, "_bump", 0)
        self._bump = getattr(self, "_bump", 0) + 2
        os.utime(self.path, (t, t))

    def test_missing_file_means_no_table(self) -> None:
        self.assertIsNone(aliases.TableSource(self.path).current())

    def test_reload_on_change_and_keep_last_good_on_bad_edit(self) -> None:
        src = aliases.TableSource(self.path)
        self.write(json.dumps(doc(rule())))
        self.assertEqual(src.current().version, "t1")
        self.write("{ not json")
        self.assertEqual(src.current().version, "t1", "a broken edit must keep the last good table")
        self.write(json.dumps(doc(rule(), version="t2")))
        self.assertEqual(src.current().version, "t2")

    def test_public_document_has_an_etag(self) -> None:
        self.write(json.dumps(doc(rule())))
        pub = aliases.TableSource(self.path).current().public()
        self.assertEqual(pub["version"], "t1")
        self.assertEqual(len(pub["etag"]), 16)


class FinalizeGlue(unittest.TestCase):
    def source(self) -> aliases.TableSource:
        src = aliases.TableSource(TABLE_PATH)
        return src

    def test_corrects_and_keeps_raw(self) -> None:
        out = aliases.finalize_with_aliases({"success": True, "transcript": "cat sayfasini ac", "provider": "zipformer"}, self.source(), "zipformer")
        self.assertEqual(out["transcript"], "chat sayfasini ac")
        self.assertEqual(out["raw_transcript"], "cat sayfasini ac")
        self.assertTrue(out["aliased"])
        self.assertEqual(out["alias_rules"], ["chat-page"])
        self.assertEqual(out["provider"], "zipformer+alias(" + TABLE_VERSION + "):chat-page")

    def test_untouched_text_still_names_the_table_that_ran(self) -> None:
        out = aliases.finalize_with_aliases({"success": True, "transcript": "my cat is sleeping", "provider": "zipformer"}, self.source(), "zipformer")
        self.assertEqual(out["transcript"], "my cat is sleeping")
        self.assertFalse(out["aliased"])
        self.assertEqual(out["provider"], "zipformer+alias(" + TABLE_VERSION + ")")

    def test_failures_and_empty_pass_through_unchanged(self) -> None:
        for res in ({"success": False, "transcript": "cat ac", "provider": "zipformer", "error": "x"}, {"success": True, "transcript": "  ", "provider": "zipformer"}):
            self.assertEqual(aliases.finalize_with_aliases(res, self.source(), "zipformer"), res)

    def test_no_table_passes_through(self) -> None:
        res = {"success": True, "transcript": "cat ac", "provider": "zipformer"}
        self.assertEqual(aliases.finalize_with_aliases(res, aliases.TableSource(Path("/nonexistent/aliases.json")), "zipformer"), res)

    def test_input_is_not_mutated(self) -> None:
        res = {"success": True, "transcript": "cat ac", "provider": "zipformer"}
        aliases.finalize_with_aliases(res, self.source(), "zipformer")
        self.assertEqual(res["transcript"], "cat ac")


if __name__ == "__main__":
    unittest.main()
