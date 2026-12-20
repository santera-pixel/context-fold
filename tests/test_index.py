"""Offline tests for the deterministic fold index and the heredoc guard: no FreeHand, no network."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import foldlib as fl  # noqa: E402

CFG = {"chars_per_token": 4.0, "budget_tokens": 500, "min_fold_tokens": 50, "digest_min_chars": 40,
       "remind_growth": 1.2, "merge_hint_tokens": 100000, "digest_target_words": [100, 300], "auto_index": True}


def user(text):
    return {"role": "user", "content": text}


def note(text):
    return {"role": "user", "content": "[harness] " + text}


def assistant(text="", calls=None):
    it = {"role": "assistant", "content": text}
    if calls:
        it["tool_calls"] = [{"id": cid, "type": "function",
                             "function": {"name": name, "arguments": json.dumps({"command": cmd})}}
                            for cid, name, cmd in calls]
    return it


def tool(cid, text):
    return {"role": "tool", "tool_call_id": cid, "content": text}


def span_items():
    return [
        user("Fix the rounding bug in src/report.py and write the notes."),
        assistant("On it.", calls=[("c1", "bash", "python src/report.py --check\nls data")]),
        tool("c1", "Traceback (most recent call last):\n  File \"src/report.py\", line 4\nValueError: bad value\n"
                   "see https://example.com/docs/page and C:\\Users\\dev\\notes.txt"),
        assistant("Patched src/report.py.", calls=[("c3", "bash", "python src/report.py --check")]),
        tool("c3", "ok, exit code 0"),
        assistant("Done: rounding fixed."),
        user("Now summarise what changed in data/ledger.csv."),
        assistant("Checking.", calls=[("c4", "bash", "wc -l data/ledger.csv")]),
        tool("c4", "Error: data/ledger.csv not found"),
        assistant("The file is missing."),
    ]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "folds").mkdir()
        (self.dir / ".state").mkdir()
        (self.dir / "log").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, items):
        (self.dir / "transcript.json").write_text(json.dumps({"items": items}), encoding="utf-8")


class TestIndexFacts(Base):
    def test_facts_pull_requests_commands_paths_errors(self):
        items = span_items()
        an = fl.analyze(items, CFG)
        self.assertEqual(an.foldable, [0, 1, 2, 3, 4, 5])       # the span before the last request
        facts = fl.index_facts(items, an.foldable)
        self.assertEqual([i for i, _ in facts["requests"]], [0])
        self.assertIn("Fix the rounding bug in src/report.py", facts["requests"][0][1])
        self.assertEqual(facts["tools"], {"bash": 2})
        self.assertEqual(facts["bash"], [("python src/report.py --check", 2)])   # first line only, counted
        self.assertIn("src/report.py", facts["paths"])
        self.assertIn("C:\\Users\\dev\\notes.txt", facts["paths"])
        self.assertFalse(any(p.startswith("example.com") for p in facts["paths"]), facts["paths"])
        self.assertEqual(len(facts["errors"]), 1)
        self.assertIn("ValueError: bad value", facts["errors"][0])

    def test_render_index_is_plain_text_and_capped(self):
        items = [user(f"request number {i}") for i in range(20)] + [assistant("ok")]
        an = fl.analyze(items, CFG)
        out = fl.render_index(fl.index_facts(items, an.foldable))
        self.assertTrue(out.startswith(fl.INDEX_HEAD))
        self.assertEqual(out.count("  · item "), 12)
        self.assertIn("7 more requests", out)
        self.assertIn("request number 0", out)
        self.assertNotIn("request number 19", out)
        cmds = [assistant("x", calls=[(f"c{i}", "bash", f"echo {i}")]) for i in range(20)]
        facts = fl.index_facts(cmds, range(len(cmds)))
        out = fl.render_index(facts)
        self.assertIn("+12 more", out)
        self.assertIn("echo 0", out)
        self.assertNotIn("echo 19", out)

    def test_empty_span_renders_nothing(self):
        self.assertEqual(fl.auto_index([], [], CFG), "")

    def test_auto_index_can_be_switched_off(self):
        items = span_items()
        an = fl.analyze(items, CFG)
        self.assertEqual(fl.auto_index(items, an.foldable, {**CFG, "auto_index": False}), "")

    def test_bash_arguments_may_be_a_plain_string(self):
        it = {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "not json"}}]}
        facts = fl.index_facts([it], [0])
        self.assertEqual(facts["tools"], {"bash": 1})
        self.assertEqual(facts["bash"], [("not json", 1)])


class TestIndexInBlocks(Base):
    def test_fold_block_carries_digest_then_index(self):
        items = span_items()
        self.write(items)
        res = fl.apply_fold(self.dir, digest="Summary: fixed rounding in src/report.py.", cfg=CFG,
                            at="2026-01-01T00:00:00Z")
        content = res.items[0]["content"]
        self.assertTrue(content.startswith("[fold block B0001]"))
        self.assertIn("Summary: fixed rounding in src/report.py.\n\n" + fl.INDEX_HEAD, content)
        self.assertIn("user requests in this span", content)
        self.assertIn("Fix the rounding bug in src/report.py", content)
        self.assertIn("bash commands:", content)
        self.assertIn("tool results reporting errors:", content)
        self.assertGreater(res.stats["index_chars"], 100)
        self.assertEqual(res.stats["digest_chars"], len("Summary: fixed rounding in src/report.py."))
        self.assertIn("-char fold index)", res.receipt)
        self.assertEqual(fl.verify_items(res.items), [])

    def test_auto_index_off_leaves_the_block_as_before(self):
        self.write(span_items())
        res = fl.apply_fold(self.dir, digest="Summary: fixed rounding in src/report.py.",
                            cfg={**CFG, "auto_index": False}, at="2026-01-01T00:00:00Z")
        self.assertTrue(res.items[0]["content"].endswith("Summary: fixed rounding in src/report.py."))
        self.assertEqual(res.stats["index_chars"], 0)
        self.assertNotIn("fold index", res.receipt)

    def test_merged_block_keeps_each_merged_blocks_header(self):
        self.write(span_items())
        fl.apply_fold(self.dir, digest="first digest: fixed rounding in src/report.py.", cfg=CFG,
                      at="2026-01-01T00:00:00Z")
        more = [user("next request"), assistant("did work"), tool("z", "noop"), user("last request"),
                assistant("ok")]
        _, items = fl.load_transcript(fl.transcript_path(self.dir))
        self.write(items + more)
        res = fl.apply_fold(self.dir, digest="second digest: summarised the notes and the follow-up.", cfg=CFG,
                            at="2026-01-01T00:01:00Z")
        self.assertEqual(res.block_id, "B0002")
        res2 = fl.merge_blocks(self.dir, ["B0001", "B0002"], digest="merged digest: both folds, covering the rounding fix and the notes.", cfg=CFG,
                               at="2026-01-01T00:02:00Z")
        content = res2.items[0]["content"]
        self.assertTrue(content.startswith("[fold block M0001]"))
        self.assertIn("merged digest: both folds, covering the rounding fix and the notes.\n\n" + fl.INDEX_HEAD, content)
        self.assertIn("blocks merged", content)
        self.assertIn("[fold block B0001] folded", content)
        self.assertIn("[fold block B0002] folded", content)
        self.assertGreater(res2.stats["index_chars"], 100)


class TestHeredocGuard(Base):
    def test_digest_line_equal_to_the_delimiter_is_refused(self):
        self.write(span_items())
        before = (self.dir / "transcript.json").read_bytes()
        for marker in ("FOLDDIGEST", "FOLDMERGE", "  FOLDDIGEST  "):
            with self.assertRaises(fl.FoldError) as cm:
                fl.apply_fold(self.dir, digest="a real digest line that is long enough\n" + marker + "\nmore text",
                              cfg=CFG)
            self.assertIn("heredoc", str(cm.exception))
        self.assertEqual((self.dir / "transcript.json").read_bytes(), before)
        self.assertFalse((self.dir / "folds" / "B0001.md").exists())

    def test_delimiter_inside_prose_is_fine(self):
        self.write(span_items())
        res = fl.apply_fold(self.dir, digest="The heredoc ends with FOLDDIGEST on its own line; fine in prose.", cfg=CFG)
        self.assertEqual(res.block_id, "B0001")


class TestStatusTelemetry(Base):
    def test_status_reports_the_last_fold_and_the_window(self):
        self.write(span_items())
        fl.apply_fold(self.dir, digest="Summary: fixed rounding in src/report.py.", cfg=CFG,
                      at="2026-01-01T00:00:00Z")
        (self.dir / "config.json").write_text(json.dumps({"context_window": 128000}), encoding="utf-8")
        (self.dir / ".state" / "meta.json").write_text(json.dumps({"last_context_tokens": 32000}), encoding="utf-8")
        calls = [{"ts": 1767225590.0, "turn": 1, "kind": "model_call", "input_tokens": 30000, "cached_tokens": 29700,
                  "cost_usd": 0.002},
                 {"ts": 1767225605.0, "turn": 2, "kind": "model_call", "input_tokens": 5000, "cached_tokens": 1000,
                  "cost_usd": 0.001},
                 {"ts": 1767225615.0, "turn": 2, "kind": "model_call", "input_tokens": 5200, "cached_tokens": 4870,
                  "cost_usd": 0.0001}]
        (self.dir / "log" / "journal.jsonl").write_text("\n".join(json.dumps(c) for c in calls) + "\n", encoding="utf-8")
        text = fl.status_text(self.dir)
        self.assertIn("last fold B0001: its call hit 20.0% vs 99.0% baseline", text)
        self.assertIn("back after 1 call(s) / 0 turn(s)", text)
        self.assertIn("context window: 32.0K / 128.0K tokens used · 75.0% left", text)
        data = fl.status_data(self.dir)
        self.assertEqual(data["telemetry"]["last_fold"]["block"], "B0001")
        self.assertTrue(data["telemetry"]["last_fold"]["recovered"])

    def test_status_without_folds_or_journal_still_works(self):
        self.write(span_items())
        text = fl.status_text(self.dir)
        self.assertNotIn("last fold", text)
        self.assertNotIn("context window:", text)


if __name__ == "__main__":
    unittest.main()
