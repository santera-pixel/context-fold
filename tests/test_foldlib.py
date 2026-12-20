"""Offline tests for Context Fold: no FreeHand, no network, synthetic transcripts only.

Run:  python -m unittest discover -s tests -v     (from the add-on folder)
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import foldlib as fl  # noqa: E402

CFG = {"chars_per_token": 4.0, "budget_tokens": 500, "min_fold_tokens": 50, "digest_min_chars": 40,
       "remind_growth": 1.2, "merge_hint_tokens": 100000, "digest_target_words": [100, 300]}


def user(text):
    return {"role": "user", "content": text}


def note(text):
    return {"role": "user", "content": "[harness] " + text}


def assistant(text="", calls=None, reasoning=None):
    it = {"role": "assistant", "content": text}
    if calls:
        it["tool_calls"] = [{"id": cid, "type": "function", "function": {"name": "bash", "arguments": json.dumps({"command": cmd})}}
                            for cid, cmd in calls]
    if reasoning:
        it["reasoning_content"] = reasoning
    return it


def tool(cid, text):
    return {"role": "tool", "tool_call_id": cid, "content": text}


def turn(tag, size=300):
    """A compact finished exchange: request, one tool round, final reply."""
    body = (tag + " ") * (size // max(1, len(tag) + 1))
    return [user(f"request {tag}: " + body),
            assistant("working", calls=[(f"call_{tag}", f"echo {tag}")]),
            tool(f"call_{tag}", f"output for {tag}: " + body),
            note(f"turn {tag} | context ..."),
            assistant("done with " + tag + ": " + body)]


DIGEST = ("Work done: handled the alpha and beta tasks. Files: C:/x/alpha.py, C:/x/beta.py. "
          "Decisions: keep Fireworks. Open: the gamma check.")


class SessionCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.cfg = dict(CFG, enabled=True)
        (self.dir / "transcript.json").write_text(json.dumps({"items": []}), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, items):
        fl.write_transcript(fl.transcript_path(self.dir), items)

    def items(self):
        return fl.load_transcript(fl.transcript_path(self.dir))[1]


class TestAnalysis(SessionCase):
    def test_classification(self):
        self.assertTrue(fl.is_request(user("hi")))
        self.assertFalse(fl.is_request(note("turn 1 | x")))
        self.assertTrue(fl.is_note(note("x")))
        block = {"role": "user", "content": "[fold block B0001] folded 4 items · ...\n\nDIGEST"}
        self.assertTrue(fl.is_block(block))
        self.assertEqual(fl.block_id(block), "B0001")
        self.assertFalse(fl.is_request(block))
        nudge = {"role": "user", "content": "[fold] Context fold is due: ..."}
        self.assertTrue(fl.is_nudge(nudge))
        self.assertFalse(fl.is_request(nudge))
        self.assertFalse(fl.is_block(nudge))

    def test_cut_is_the_last_request(self):
        items = turn("a") + turn("b")
        an = fl.analyze(items, self.cfg)
        self.assertEqual(an.cut, len(turn("a")))
        self.assertEqual(an.foldable, list(range(an.cut)))
        self.assertEqual(an.foldable[-1], an.cut - 1)
        self.assertGreater(an.foldable_tokens, 100)
        self.assertGreater(an.kept_tokens, 10)

    def test_no_request_means_nothing_foldable(self):
        an = fl.analyze([assistant("hi")], self.cfg)
        self.assertIsNone(an.cut)
        self.assertEqual(an.foldable, [])

    def test_next_id_counts_existing_blocks(self):
        items = [user("[fold block B0007] folded 4 items\n\nold digest")] + turn("a")
        an = fl.analyze(items, self.cfg)
        self.assertEqual(an.next_id, "B0008")
        self.assertEqual(an.blocks[0][1], "B0007")

    def test_notes_are_foldable_not_boundaries(self):
        items = turn("a") + [note("turn 9 | status"), user("go on")]
        an = fl.analyze(items, self.cfg)
        self.assertEqual(an.cut, len(turn("a")) + 1)
        self.assertIn(len(turn("a")), an.foldable)     # the note is inside the foldable span


class TestApply(SessionCase):
    def test_apply_folds_only_before_the_current_request(self):
        items = turn("a") + turn("b") + [user("now do C"), assistant("on it")]
        self.write(items)
        an = fl.analyze(items, self.cfg)
        res = fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg, at="2026-01-01T00:00:00Z")
        out = self.items()
        self.assertEqual(len(out), 1 + (len(items) - an.cut))
        self.assertTrue(fl.is_block(out[0]))
        self.assertEqual(fl.block_id(out[0]), "B0001")
        self.assertIn(DIGEST + "\n\n" + fl.INDEX_HEAD, out[0]["content"])   # digest, then the fold index
        self.assertIn("archive:", out[0]["content"].splitlines()[0])
        self.assertEqual(out[1:], items[an.cut:])
        self.assertEqual(res.block_id, "B0001")
        self.assertIn("folded", res.receipt)
        arch = self.dir / "folds" / "B0001.md"
        self.assertTrue(arch.is_file())
        text = arch.read_text(encoding="utf-8")
        self.assertIn("request a:", text)
        self.assertIn("output for b:", text)
        self.assertRegex(text, r"(?m)^000001\| ")
        self.assertIn("════════ item 0 · user ════════", text)
        self.assertIn("[tool call call_a · bash]", text)
        state = fl.load_state(self.dir)
        self.assertEqual(len(state["folds"]), 1)
        self.assertEqual(state["folds"][0]["items"], an.cut)
        self.assertEqual(state["last_nudge_tokens"], 0)

    def test_second_fold_keeps_earlier_blocks_untouched(self):
        items = turn("a") + turn("b") + [user("m1")]
        self.write(items)
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg, at="T1")
        first = self.items()
        block1 = first[0]["content"]
        second_round = first + turn("c") + [user("m2")]
        self.write(second_round)
        res = fl.apply_fold(self.dir, digest=DIGEST + " second", cfg=self.cfg, at="T2")
        out = self.items()
        self.assertEqual(fl.block_id(out[0]), "B0001")
        self.assertEqual(out[0]["content"], block1)             # unchanged: the cache prefix survives
        self.assertEqual(fl.block_id(out[1]), "B0002")
        self.assertIn("second" + "\n\n" + fl.INDEX_HEAD, out[1]["content"])
        self.assertEqual(res.block_id, "B0002")
        self.assertTrue((self.dir / "folds" / "B0002.md").is_file())

    def test_refuses_empty_and_short_digests(self):
        self.write(turn("a") + turn("b") + [user("now")])
        with self.assertRaises(fl.FoldError) as cm:
            fl.apply_fold(self.dir, digest="  \n ", cfg=self.cfg)
        self.assertIn("empty digest", str(cm.exception))
        with self.assertRaises(fl.FoldError) as cm:
            fl.apply_fold(self.dir, digest="too short", cfg=self.cfg)
        self.assertIn("too short", str(cm.exception))
        res = fl.apply_fold(self.dir, digest="x" * 50, cfg=self.cfg, force=True)
        self.assertEqual(res.block_id, "B0001")

    def test_refuses_when_nothing_is_foldable(self):
        self.write([user("only request"), assistant("ok")])
        with self.assertRaises(fl.FoldError) as cm:
            fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)
        self.assertIn("nothing to fold", str(cm.exception))

    def test_dry_run_writes_nothing(self):
        items = turn("a") + turn("b") + [user("now")]
        self.write(items)
        before = (self.dir / "transcript.json").read_bytes()
        res = fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg, dry_run=True)
        self.assertIn("DRY RUN", res.receipt)
        self.assertEqual((self.dir / "transcript.json").read_bytes(), before)
        self.assertFalse((self.dir / "folds").exists())

    def test_refuses_a_cut_that_splits_a_tool_pair(self):
        items = [user("r1"), assistant("x", calls=[("c1", "echo")]), user("r2"), tool("c1", "late"), assistant("ok")]
        self.write(items)
        with self.assertRaises(fl.FoldError) as cm:
            fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg, force=True)
        self.assertIn("splits", str(cm.exception))
        self.assertEqual(self.items(), items)

    def test_refuses_a_tiny_span_unless_forced(self):
        self.write([user("r1"), assistant("short"), user("r2"), assistant("ok")])
        with self.assertRaises(fl.FoldError) as cm:
            fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)
        self.assertIn("nothing worth folding", str(cm.exception))
        self.assertEqual(fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg, force=True).block_id, "B0001")


class TestMerge(SessionCase):
    def _two_blocks(self):
        self.write(turn("a") + turn("b") + [user("m1")])
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg, at="T1")
        items = self.items() + turn("c") + turn("d") + [user("m2")]
        self.write(items)
        fl.apply_fold(self.dir, digest=DIGEST + " two", cfg=self.cfg, at="T2")
        return self.items()

    def test_parse_block_spec(self):
        self.assertEqual(fl.parse_block_spec(["B0001-B0003"]), ["B0001", "B0002", "B0003"])
        self.assertEqual(fl.parse_block_spec(["B0002", "b0001"]), ["B0002", "B0001"])
        self.assertEqual(fl.parse_block_spec(["B0001..B0002,B0004"]), ["B0001", "B0002", "B0004"])
        with self.assertRaises(fl.FoldError):
            fl.parse_block_spec(["nope"])
        with self.assertRaises(fl.FoldError):
            fl.parse_block_spec(["B0003-B0001"])

    def test_merge_adjacent_blocks(self):
        items = self._two_blocks()
        self.assertEqual([fl.block_id(i) for i in items[:2]], ["B0001", "B0002"])
        res = fl.merge_blocks(self.dir, ["B0001", "B0002"], digest="Merged: " + DIGEST, cfg=self.cfg, at="T3")
        out = self.items()
        self.assertEqual(res.block_id, "M0001")
        self.assertEqual(fl.block_id(out[0]), "M0001")
        self.assertIn("Merged: " + DIGEST + "\n\n" + fl.INDEX_HEAD, out[0]["content"])
        self.assertEqual(out[1:], items[2:])
        arch = (self.dir / "folds" / "M0001.md").read_text(encoding="utf-8")
        self.assertIn("block B0001", arch)
        self.assertIn("block B0002", arch)
        self.assertEqual(len(fl.load_state(self.dir)["merges"]), 1)

    def test_merge_refuses_missing_and_single(self):
        self._two_blocks()
        with self.assertRaises(fl.FoldError) as cm:
            fl.merge_blocks(self.dir, ["B0001", "B0009"], digest=DIGEST, cfg=self.cfg)
        self.assertIn("no such block", str(cm.exception))
        with self.assertRaises(fl.FoldError):
            fl.merge_blocks(self.dir, ["B0001"], digest=DIGEST, cfg=self.cfg)
        with self.assertRaises(fl.FoldError) as cm:
            fl.merge_blocks(self.dir, ["B0001", "B0002"], digest="", cfg=self.cfg)
        self.assertIn("empty digest", str(cm.exception))


class TestNudge(SessionCase):
    def test_under_budget_no_notice(self):
        self.write(turn("a") + [user("now")])
        cfg = dict(self.cfg, budget_tokens=10 ** 6)
        self.assertIsNone(fl.maybe_nudge(self.dir, cfg=cfg))
        self.assertFalse(any(fl.is_nudge(i) for i in self.items()))

    def test_notice_is_added_once_then_waits_for_growth(self):
        items = turn("a") * 6 + [user("now")]
        self.write(items)
        cfg = dict(self.cfg, budget_tokens=500)
        text = fl.maybe_nudge(self.dir, cfg=cfg)
        self.assertIsNotNone(text)
        self.assertTrue(text.startswith("[fold]"))
        self.assertIn("fh-fold apply <<'FOLDDIGEST'", text)
        out = self.items()
        self.assertEqual(out[:-1], items)
        self.assertTrue(fl.is_nudge(out[-1]))
        self.assertEqual(len(out), len(items) + 1)
        # no growth: no second notice
        self.assertIsNone(fl.maybe_nudge(self.dir, cfg=cfg))
        self.assertEqual(len(self.items()), len(items) + 1)
        # the notice is consumed by the next turn: a new request becomes the boundary, the notice is foldable
        self.write(out + [user("next request")])
        an = fl.analyze(self.items(), cfg)
        self.assertEqual(an.cut, len(out))
        self.assertIn(len(out) - 1, an.foldable)
        # bigger span: second notice
        self.write(out + turn("g", size=700) + [user("next request")])
        self.assertIsNotNone(fl.maybe_nudge(self.dir, cfg=cfg))
        self.assertEqual(fl.load_state(self.dir)["nudges"], 2)

    def test_muted_session_is_never_nudged(self):
        self.write(turn("a") * 6 + [user("now")])
        cfg = dict(self.cfg, budget_tokens=500)
        fl.set_disabled(self.dir, True)
        self.assertIsNone(fl.maybe_nudge(self.dir, cfg=cfg))
        fl.set_disabled(self.dir, False)
        self.assertIsNotNone(fl.maybe_nudge(self.dir, cfg=cfg))

    def test_fold_resets_the_notice_counter(self):
        self.write(turn("a") * 6 + [user("now")])
        cfg = dict(self.cfg, budget_tokens=500)
        self.assertIsNotNone(fl.maybe_nudge(self.dir, cfg=cfg))
        self.write(self.items() + [user("next"), assistant("x"), user("again")])
        fl.apply_fold(self.dir, digest=DIGEST, cfg=cfg)
        st = fl.load_state(self.dir)
        self.assertEqual(st["last_nudge_tokens"], 0)
        self.assertEqual(len(st["folds"]), 1)

    def test_notice_text_names_the_real_span(self):
        items = turn("a") * 6 + [user("now")]
        self.write(items)
        cfg = dict(self.cfg, budget_tokens=500)
        an = fl.analyze(items, cfg)
        text = fl.nudge_text(self.dir, an, cfg, {})
        self.assertIn(f"transcript items {an.foldable[0]}–{an.foldable[-1]}", text)
        self.assertIn("block B0001", text)
        self.assertIn("folds/B0001.md", text)


class TestVerify(unittest.TestCase):
    def test_balanced_transcript_is_clean(self):
        self.assertEqual(fl.verify_items(turn("a") + turn("b")), [])

    def test_orphan_tool_result_is_reported(self):
        errs = fl.verify_items([user("r"), tool("ghost", "late"), assistant("ok")])
        self.assertTrue(any("no earlier tool call" in e for e in errs))

    def test_missing_tool_result_is_reported(self):
        errs = fl.verify_items([user("r"), assistant("x", calls=[("c1", "echo")])])
        self.assertTrue(any("without a result" in e for e in errs))



class TestSessionTitle(SessionCase):
    def _session(self, messages, title=None):
        sj = {"id": self.dir.name, "cwd": str(self.dir), "created": "2026-01-01T00:00:00+0000"}
        if title is not None:
            sj["title"] = title
        (self.dir / "session.json").write_text(json.dumps(sj), encoding="utf-8")
        if messages is not None:
            (self.dir / "messages.json").write_text(json.dumps(
                [{"items": 0, "text": m, "time": 1.0} for m in messages]), encoding="utf-8")

    def test_fold_keeps_the_real_first_message_as_the_session_title(self):
        long = "please refactor the quokka store and " + " ".join("word" + str(i) for i in range(30))
        self._session([long, "second message"])
        self.write(turn("a") + [user("now do C"), assistant("on it")])
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg, at="2026-01-01T00:00:00Z")
        self.assertTrue(fl.is_block(self.items()[0]))            # the first message is now a fold header
        data = json.loads((self.dir / "session.json").read_text(encoding="utf-8"))
        self.assertTrue(data["title"].startswith("please refactor the quokka store"))
        self.assertLessEqual(len(data["title"]), 80)
        self.assertTrue(data["title"].endswith(fl._clip_title(long)[-1]))
        self.assertEqual(data["title"], fl._clip_title(long))

    def test_existing_title_is_never_overwritten(self):
        self._session(["first message"], title="my name for it")
        self.write(turn("a") + [user("now do C"), assistant("on it")])
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg, at="2026-01-01T00:00:00Z")
        data = json.loads((self.dir / "session.json").read_text(encoding="utf-8"))
        self.assertEqual(data["title"], "my name for it")

    def test_no_messages_means_no_title_is_invented(self):
        self._session(None)
        self.write(turn("a") + [user("now do C"), assistant("on it")])
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg, at="2026-01-01T00:00:00Z")
        data = json.loads((self.dir / "session.json").read_text(encoding="utf-8"))
        self.assertNotIn("title", data)


if __name__ == "__main__":
    unittest.main()


class TestGate(SessionCase):
    def _due(self):
        self.write(turn("a") * 4 + [user("now"), assistant("ok")])
        return dict(self.cfg, budget_tokens=300)

    def test_blocks_other_commands_when_due(self):
        cfg = self._due()
        reason = fl.gate_decision(self.dir, "ls -la", cfg=cfg)
        self.assertIsNotNone(reason)
        self.assertIn("your command was NOT run", reason)
        self.assertIn("fh-fold apply <<'FOLDDIGEST'", reason)
        self.assertIn("block B0001", reason)
        self.assertEqual(self.items()[-1]["role"], "assistant")       # the gate never edits the transcript
        self.assertEqual(fl.load_state(self.dir)["gate_blocks"], 1)

    def test_allows_fold_commands(self):
        cfg = self._due()
        self.assertIsNone(fl.gate_decision(self.dir, "fh-fold apply <<'FOLDDIGEST'\n...\nFOLDDIGEST", cfg=cfg))
        self.assertIsNone(fl.gate_decision(self.dir, "FOO=1 fh-fold status", cfg=cfg))
        self.assertTrue(fl.is_fold_command("  ./fh-fold merge B0001-B0002"))

    def test_no_gate_under_budget_or_muted(self):
        self._due()
        self.assertIsNone(fl.gate_decision(self.dir, "ls", cfg=dict(self.cfg, budget_tokens=10 ** 6)))
        cfg = dict(self.cfg, budget_tokens=300)
        fl.set_disabled(self.dir, True)
        self.assertIsNone(fl.gate_decision(self.dir, "ls", cfg=cfg))

    def test_gate_text_fits_the_hook_limit(self):
        cfg = self._due()
        an = fl.analyze(self.items(), cfg)
        self.assertLessEqual(len(fl.gate_text(self.dir, an, cfg, {})), 1000)
        self.assertLessEqual(len(fl.nudge_text(self.dir, an, cfg, {})), 2000)

    def test_receipt_carries_the_merge_hint_when_the_stack_is_big(self):
        cfg = dict(self.cfg, budget_tokens=300, merge_hint_tokens=100)
        self.write(turn("a") * 4 + [user("m1")])
        fl.apply_fold(self.dir, digest=DIGEST, cfg=cfg, at="T1")
        self.write(self.items() + turn("b") * 4 + [user("m2")])
        fl.apply_fold(self.dir, digest=DIGEST + " two", cfg=cfg, at="T2")
        self.write(self.items() + turn("c") * 4 + [user("m3")])
        res = fl.apply_fold(self.dir, digest=DIGEST + " three", cfg=cfg, at="T3")
        self.assertIn("fh-fold merge B0001-B0002", res.receipt)


class TestMergeGate(SessionCase):
    def _three_blocks(self):
        cfg = dict(self.cfg, budget_tokens=300, merge_hint_tokens=150)
        self.write(turn("a", 400) * 3 + [user("req0")])
        for k, at in enumerate(("T1", "T2", "T3")):
            if k:
                self.write(self.items() + turn("x", 400) * 3 + [user(f"req{k}")])
            fl.apply_fold(self.dir, digest=DIGEST + f" part {k}", cfg=cfg, at=at)
        return cfg

    def test_gate_blocks_with_merge_directive(self):
        cfg = self._three_blocks()
        self.assertEqual([b["id"] for b in fl.status_data(self.dir, cfg)["blocks"]], ["B0001", "B0002", "B0003"])
        reason = fl.gate_decision(self.dir, "ls", cfg=cfg)
        self.assertIsNotNone(reason)
        self.assertIn("context fold merge due", reason)
        self.assertIn("fh-fold merge B0001-B0002 <<'FOLDMERGE'", reason)
        self.assertIn("block M0001", reason)
        self.assertLessEqual(len(reason), 1000)

    def test_fold_wins_when_both_due(self):
        cfg = self._three_blocks()
        self.write(self.items() + [user("raw " * 200), assistant("ok"), user("now what")])
        reason = fl.gate_decision(self.dir, "ls", cfg=dict(cfg, budget_tokens=50))
        self.assertIn("fh-fold apply <<'FOLDDIGEST'", reason)

    def test_merge_notice_is_nudged_once(self):
        cfg = self._three_blocks()
        t1 = fl.maybe_nudge(self.dir, cfg=cfg, event="post_turn")
        self.assertIsNotNone(t1)
        self.assertIn("MERGE REQUIRED NOW", t1)
        self.assertIn("fh-fold merge B0001-B0002 <<'FOLDMERGE'", t1)
        self.assertIsNone(fl.maybe_nudge(self.dir, cfg=cfg, event="post_turn"))

    def test_mixed_ids_are_listed_explicitly(self):
        cfg = self._three_blocks()
        fl.merge_blocks(self.dir, ["B0001", "B0002"], digest=DIGEST + " merged", cfg=cfg, at="T4")
        self.assertEqual([b["id"] for b in fl.status_data(self.dir, cfg)["blocks"]], ["M0001", "B0003"])
        self.assertEqual(self.items()[0]["content"][12:17], "M0001")
        self.write(self.items() + turn("y", 300) * 2 + [user("req9")])
        fl.apply_fold(self.dir, digest=DIGEST + " nine", cfg=cfg, at="T5")
        reason = fl.gate_decision(self.dir, "ls", cfg=cfg)
        self.assertIn("fh-fold merge M0001 B0003", reason or "")
        self.assertIn("block M0002", reason or "")


class TestGateSafetyValve(SessionCase):
    def test_bypass_after_max_blocks(self):
        self.write(turn("a") * 4 + [user("now"), assistant("ok")])
        cfg = dict(self.cfg, budget_tokens=300, gate_max_blocks=2)
        self.assertIsNotNone(fl.gate_decision(self.dir, "ls", cfg=cfg))
        self.assertIsNotNone(fl.gate_decision(self.dir, "ls", cfg=cfg))
        self.assertIsNone(fl.gate_decision(self.dir, "ls", cfg=cfg))            # third call is let through
        self.assertEqual(fl.load_state(self.dir)["gate_bypass"], 1)

    def test_a_fold_resets_the_streak(self):
        self.write(turn("a") * 4 + [user("now"), assistant("ok")])
        cfg = dict(self.cfg, budget_tokens=300, gate_max_blocks=2)
        fl.gate_decision(self.dir, "ls", cfg=cfg)
        fl.gate_decision(self.dir, "ls", cfg=cfg)
        fl.apply_fold(self.dir, digest=DIGEST, cfg=cfg, at="T1")
        self.write(self.items() + turn("b") * 4 + [user("later")])
        self.assertIsNotNone(fl.gate_decision(self.dir, "ls", cfg=cfg))         # blocked again after the fold reset it


class TestCompactionHandover(SessionCase):
    def _due(self):
        self.write(turn("a") * 4 + [user("now"), assistant("ok")])
        return dict(self.cfg, budget_tokens=300, compact_veto_max=2)

    def test_veto_returns_directive_and_counts(self):
        cfg = self._due()
        note = fl.compaction_decision(self.dir, cfg=cfg)
        self.assertIsNotNone(note)
        self.assertIn("compaction was deferred", note)
        self.assertIn("fh-fold apply <<'FOLDDIGEST'", note)
        self.assertIn("block B0001", note)
        self.assertLessEqual(len(note), 1000)
        self.assertEqual(fl.load_state(self.dir)["compact_vetoes"], 1)

    def test_veto_stops_at_cap(self):
        cfg = self._due()
        self.assertIsNotNone(fl.compaction_decision(self.dir, cfg=cfg))
        self.assertIsNotNone(fl.compaction_decision(self.dir, cfg=cfg))
        self.assertIsNone(fl.compaction_decision(self.dir, cfg=cfg))

    def test_veto_yields_when_muted_or_nothing_to_fold(self):
        cfg = self._due()
        fl.set_disabled(self.dir, True)
        self.assertIsNone(fl.compaction_decision(self.dir, cfg=cfg))
        fl.set_disabled(self.dir, False)
        self.write([user("only a request")])
        self.assertIsNone(fl.compaction_decision(self.dir, cfg=cfg))

    def test_fold_resets_veto_count(self):
        cfg = self._due()
        fl.compaction_decision(self.dir, cfg=cfg)
        fl.compaction_decision(self.dir, cfg=cfg)
        fl.apply_fold(self.dir, digest=DIGEST, cfg=cfg, at="T1")
        self.assertEqual(fl.load_state(self.dir)["compact_vetoes"], 0)


def attachment(*names):
    """What "freehand see" appends: bare image file names in a text part next to the image parts."""
    return {"role": "user", "content": [{"type": "text", "text": "; ".join(names)},
                                        {"type": "input_image", "image_url": "data:image/png;base64,AAAA", "detail": "high"}]}


class TestAttachment(SessionCase):
    def test_single_and_multi_labels_are_attachments(self):
        self.assertTrue(fl.is_attachment(attachment("shot.png")))
        self.assertTrue(fl.is_attachment(attachment("a.png", "b.jpg")))
        self.assertTrue(fl.is_attachment(attachment("my shot 2.webp")))
        self.assertFalse(fl.is_request(attachment("shot.png")))

    def test_truncated_long_label_is_an_attachment(self):
        att = attachment("x" * 500)
        att["content"][0]["text"] = att["content"][0]["text"][:400]     # see cuts the label list at 400 chars
        self.assertEqual(len(att["content"][0]["text"]), 400)
        self.assertTrue(fl.is_attachment(att))

    def test_prose_with_image_stays_a_request(self):
        it = {"role": "user", "content": [{"type": "text", "text": "look at this screenshot and fix the button"},
                                          {"type": "input_image", "image_url": "data:image/png;base64,AAAA"}]}
        self.assertFalse(fl.is_attachment(it))
        self.assertTrue(fl.is_request(it))
        self.assertTrue(fl.is_request(user("here")))

    def test_label_must_be_bare_image_files(self):
        self.assertFalse(fl.is_attachment(attachment("report.pdf")))
        self.assertFalse(fl.is_attachment(attachment("C:/temp/shot.png")))
        self.assertFalse(fl.is_attachment({"role": "assistant", "content": attachment("a.png")["content"]}))
        self.assertFalse(fl.is_attachment({"role": "user", "content": [{"type": "text", "text": "shot.png"}]}))

    def test_screenshot_reply_keeps_the_cut_on_the_request(self):
        self.write(turn("a") * 4 + [user("now"), attachment("v2-drawer.png"), assistant("ok")])
        cfg = dict(self.cfg, budget_tokens=300)
        an = fl.analyze(self.items(), cfg)
        self.assertEqual(self.items()[an.cut]["content"], "now")
        res = fl.apply_fold(self.dir, digest=DIGEST, cfg=cfg, at="T1")
        self.assertIn("block B0001", res.receipt)

    def test_attachment_before_the_cut_is_foldable(self):
        items = turn("a") * 4 + [attachment("mid.png"), user("now"), assistant("ok")]
        self.write(items)
        an = fl.analyze(self.items(), dict(self.cfg, budget_tokens=300))
        self.assertEqual(self.items()[an.cut]["content"], "now")
        self.assertIn(len(items) - 3, an.foldable)


class TestProactive(SessionCase):
    def test_context_usage_reads_the_harness_note(self):
        items = turn("a") * 4 + [note("turn 9 | context 91,000 / 100,000 tokens | total in 1 | $0"), user("now")]
        an = fl.analyze(items, self.cfg)
        used, window = fl.context_usage(items, an, self.cfg, self.dir)
        self.assertEqual((used, window), (91000, 100000))

    def test_window_comes_from_the_session_config(self):
        (self.dir / "config.json").write_text(json.dumps({"context_window": 256000}), encoding="utf-8")
        items = turn("a") * 4 + [user("now")]
        an = fl.analyze(items, self.cfg)
        self.assertEqual(fl.context_usage(items, an, self.cfg, self.dir), (an.total_tokens, 256000))

    def test_proactive_limit_triggers_fold_due(self):
        cfg = dict(self.cfg, budget_tokens=100000, proactive_pct=85, proactive_cap_pct=30)
        items = turn("a") * 4 + [note("turn 9 | context 91,000 / 100,000 tokens | x"), user("now")]
        self.write(items)
        an = fl.analyze(items, cfg)
        reason = fl.fold_due_for(self.dir, items, an, cfg)
        self.assertIsNotNone(reason)
        self.assertIn("proactive limit", reason)
        self.assertIn("91%", reason)

    def test_proactive_cap_triggers(self):
        cfg = dict(self.cfg, budget_tokens=100000, proactive_pct=85, proactive_cap_pct=5, context_window=2000)
        items = turn("a") * 4 + [user("now")]
        self.write(items)
        an = fl.analyze(items, cfg)
        self.assertLess(an.foldable_tokens, 100000)
        self.assertGreaterEqual(an.foldable_tokens, 100)
        reason = fl.fold_due_for(self.dir, items, an, cfg)
        self.assertIsNotNone(reason)
        self.assertIn("proactive fold cap", reason)

    def test_not_due_when_the_window_is_roomy(self):
        cfg = dict(self.cfg, budget_tokens=100000, proactive_pct=85, proactive_cap_pct=30, context_window=100000)
        items = turn("a") * 4 + [user("now")]
        self.write(items)
        an = fl.analyze(items, cfg)
        self.assertIsNone(fl.fold_due_for(self.dir, items, an, cfg))

    def test_proactive_fold_drives_nudge_gate_and_compaction(self):
        cfg = dict(self.cfg, budget_tokens=100000, proactive_pct=85, proactive_cap_pct=30, compact_veto_max=2)
        self.write(turn("a") * 4 + [note("turn 9 | context 91,000 / 100,000 tokens | x"), user("now"), assistant("ok")])
        text = fl.maybe_nudge(self.dir, cfg=cfg)
        self.assertIsNotNone(text)
        self.assertIn("proactive limit", text)
        self.assertIsNotNone(fl.gate_decision(self.dir, "ls", cfg=cfg))
        self.assertIsNotNone(fl.compaction_decision(self.dir, cfg=cfg))

    def test_stale_note_is_ignored(self):
        cfg = dict(self.cfg, budget_tokens=100000, proactive_pct=85, proactive_cap_pct=30, context_window=100000)
        items = (turn("a") * 2 + [note("turn 9 | context 91,000 / 100,000 tokens | x"),
                                  {"role": "user", "content": "[fold block B0009] old digest of earlier work"},
                                  user("now")])
        self.write(items)
        an = fl.analyze(self.items(), cfg)
        used, _ = fl.context_usage(self.items(), an, cfg, self.dir)
        self.assertEqual(used, an.total_tokens)
        self.assertIsNone(fl.fold_due_for(self.dir, self.items(), an, cfg))


class TestGateHardening(SessionCase):
    def _due(self):
        self.write(turn("a") * 4 + [user("now"), assistant("ok")])
        return dict(self.cfg, budget_tokens=300, gate_max_blocks=0)

    def test_gate_allow_regex_passes_the_command(self):
        cfg = dict(self._due(), gate_allow=["^ls( |$)", "git status"])
        self.assertIsNone(fl.gate_decision(self.dir, "ls -la", cfg=cfg))
        self.assertIsNone(fl.gate_decision(self.dir, "cd x && git status", cfg=cfg))
        self.assertIsNotNone(fl.gate_decision(self.dir, "rm -rf build", cfg=cfg))
        self.assertIsNotNone(fl.gate_decision(self.dir, "ls -la", cfg=self._due()))

    def test_invalid_allow_regex_is_ignored(self):
        cfg = dict(self._due(), gate_allow=["(unclosed"])
        self.assertIsNotNone(fl.gate_decision(self.dir, "ls", cfg=cfg))

    def test_expired_gate_lets_one_command_through(self):
        cfg = dict(self._due(), gate_ttl_s=60)
        self.assertIsNotNone(fl.gate_decision(self.dir, "ls", cfg=cfg))
        st = fl.load_state(self.dir)
        self.assertTrue(st.get("gate_since"))
        st["gate_since"] = "2020-01-01T00:00:00Z"
        fl.save_state(self.dir, st)
        self.assertIsNone(fl.gate_decision(self.dir, "ls", cfg=cfg))       # expired: one command runs
        st = fl.load_state(self.dir)
        self.assertEqual(st["gate_streak"], 0)
        self.assertIsNone(st["gate_since"])
        self.assertEqual(st["gate_bypass"], 1)
        self.assertIsNotNone(fl.gate_decision(self.dir, "ls", cfg=cfg))    # the gate re-arms

    def test_kill_switch_env(self):
        import os
        cfg = self._due()
        old = os.environ.get("FH_FOLD_GATE")
        os.environ["FH_FOLD_GATE"] = "0"
        try:
            self.assertIsNone(fl.gate_decision(self.dir, "ls", cfg=cfg))
        finally:
            if old is None:
                os.environ.pop("FH_FOLD_GATE", None)
            else:
                os.environ["FH_FOLD_GATE"] = old

    def test_fold_resets_gate_since(self):
        cfg = dict(self._due(), gate_ttl_s=60)
        self.assertIsNotNone(fl.gate_decision(self.dir, "ls", cfg=cfg))
        self.assertTrue(fl.load_state(self.dir).get("gate_since"))
        fl.apply_fold(self.dir, digest=DIGEST, cfg=dict(self.cfg, budget_tokens=300), at="T1")
        self.assertIsNone(fl.load_state(self.dir).get("gate_since"))


class TestChecklist(SessionCase):
    def _items(self):
        return [user("please fix the quokka migration in C:/proj/quokka_store.py"),
                assistant("working", calls=[("call_q", "bash build")]),
                tool("call_q", "build output" + chr(10) + "RuntimeError: quokka exploded badly"),
                note("turn q | context 900 / 256,000 tokens"),
                assistant("done: patched C:/proj/quokka_store.py"),
                user("now do the next thing")]

    def test_nudge_carries_the_index_facts_checklist(self):
        items = self._items()
        self.write(items)
        cfg = dict(self.cfg, budget_tokens=10)
        an = fl.analyze(items, cfg)
        text = fl.nudge_text(self.dir, an, cfg, {})
        self.assertIn("fold index will carry these facts", text)
        self.assertIn("quokka migration", text)
        self.assertIn("quokka_store.py", text)
        self.assertIn("RuntimeError", text)
        self.assertLessEqual(len(text), 2000)

    def test_gate_and_compaction_carry_a_short_fact_line(self):
        items = self._items()
        self.write(items)
        cfg = dict(self.cfg, budget_tokens=10)
        an = fl.analyze(items, cfg)
        gate = fl.gate_text(self.dir, an, cfg, {})
        self.assertIn("Keep in the digest:", gate)
        self.assertIn("quokka", gate)
        self.assertLessEqual(len(gate), 1000)
        note_text = fl.compaction_text(self.dir, an, cfg, {})
        self.assertIn("Keep in the digest:", note_text)
        self.assertLessEqual(len(note_text), 1000)

    def test_checklist_is_empty_without_foldable_items(self):
        items = [user("only a request")]
        self.write(items)
        an = fl.analyze(items, self.cfg)
        self.assertEqual(fl.fold_checklist(self.dir, an), [])
        self.assertEqual(fl.fold_fact_line(self.dir, an), "")
