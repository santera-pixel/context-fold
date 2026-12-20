"""Offline tests for 0.8.0 Recall & quality: find across archives and digests, verify, alarms, CLI, panel keys.

Run:  python -m unittest discover -s tests -v     (from the add-on folder)
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import foldlib as fl  # noqa: E402
import fold  # noqa: E402
from test_foldlib import CFG, DIGEST, SessionCase, assistant, note, tool, turn, user  # noqa: E402

BODY = ("the zebra crossing mark ZEBRA-41 lives in C:/proj/alpha.py and was decided in the beta review; "
        "lots of filler words to make the line long enough for a sensible transcript item ")


def wide(tag):
    """A big finished exchange whose text carries searchable markers."""
    return [user(f"request {tag}: " + BODY + tag),
            assistant("working " + tag, calls=[(f"call_{tag}", f"echo {tag}")]),
            tool(f"call_{tag}", f"tool output {tag}: " + BODY),
            note(f"turn {tag} | context 1,000 / 256,000 tokens"),
            assistant("done with " + tag + ": " + BODY)]


class FoldedCase(SessionCase):
    def setUp(self):
        super().setUp()
        self.write(wide("one") + wide("two") + [user("now do the next thing")])
        self.res = fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg, at="2026-01-01T00:00:00Z")
        self.bid = self.res.block_id


class TestFind(FoldedCase):
    def test_finds_in_archive_with_line_and_item(self):
        res = fl.find_in_session(self.dir, "ZEBRA-41")
        self.assertTrue(res["hits"])
        self.assertEqual(res["archives"], 1)
        h = res["hits"][0]
        self.assertEqual(h["source"], "archive")
        self.assertEqual(h["block"], self.bid)
        self.assertEqual(h["file"], f"folds/{self.bid}.md")
        self.assertIn("ZEBRA-41", h["text"])
        self.assertNotIn("|", h["text"][:8])
        self.assertIn("item", h)
        raw = (fl.folds_dir(self.dir) / f"{self.bid}.md").read_text(encoding="utf-8").splitlines()
        self.assertIn("ZEBRA-41", raw[h["line"] - 1])

    def test_case_and_regex(self):
        self.assertTrue(fl.find_in_session(self.dir, "zebra-41")["hits"])
        self.assertFalse(fl.find_in_session(self.dir, "zebra-41", ignore_case=False)["hits"])
        self.assertTrue(fl.find_in_session(self.dir, r"ZEBRA-\d+", regex=True)["hits"])
        with self.assertRaises(fl.FoldError):
            fl.find_in_session(self.dir, "([", regex=True)
        with self.assertRaises(fl.FoldError):
            fl.find_in_session(self.dir, "")

    def test_context_lines_and_limit(self):
        res = fl.find_in_session(self.dir, "ZEBRA-41", context=1)
        h = res["hits"][0]
        self.assertEqual(len(h["before"]), 1)
        self.assertEqual(h["before"][0]["line"], h["line"] - 1)
        lim = fl.find_in_session(self.dir, "ZEBRA-41", limit=1)
        self.assertLessEqual(len(lim["hits"]), 1)
        self.assertTrue(lim["truncated"])

    def test_digest_hits_are_searched_after_archives(self):
        res = fl.find_in_session(self.dir, "gamma check")
        srcs = [h["source"] for h in res["hits"]]
        self.assertIn("digest", srcs)
        # an item that was never archived (the trailing request) is not a hit target
        res2 = fl.find_in_session(self.dir, "now do the next thing")
        self.assertFalse([h for h in res2["hits"] if h["source"] == "archive"])

    def test_find_text_shows_locations_and_footer(self):
        res = fl.find_in_session(self.dir, "ZEBRA-41", limit=2)
        text = fl.find_text(res)
        self.assertIn(f"folds/{self.bid}.md:", text)
        self.assertIn("> ", text)
        self.assertIn("fh-fold show", text)
        self.assertIn("full line: sed", text)
        none = fl.find_text(fl.find_in_session(self.dir, "no-such-string-xyz"))
        self.assertIn("no match", none)


class TestVerify(FoldedCase):
    def test_ok_for_fresh_fold(self):
        res = fl.verify_session(self.dir, self.cfg)
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(res["blocks"]), 1)
        b = res["blocks"][0]
        self.assertEqual(b["id"], self.bid)
        self.assertTrue(b["restorable"])
        self.assertEqual(b["state"], "fold")
        self.assertIn("fh-fold verify: OK", fl.verify_text(res))

    def test_missing_archive_is_a_problem(self):
        (fl.folds_dir(self.dir) / f"{self.bid}.md").unlink()
        res = fl.verify_session(self.dir, self.cfg)
        self.assertFalse(res["ok"])
        self.assertTrue(any("archive" in p for p in res["problems"]))
        self.assertIn("PROBLEMS FOUND", fl.verify_text(res))

    def test_missing_raw_for_fold_is_warning_and_not_restorable(self):
        (fl.folds_dir(self.dir) / f"{self.bid}.json").unlink()
        res = fl.verify_session(self.dir, self.cfg)
        self.assertTrue(res["ok"], res["problems"])
        self.assertFalse(res["blocks"][0]["restorable"])
        self.assertTrue(any("raw" in w for w in res["blocks"][0]["warnings"]))

    def test_corrupt_raw_is_a_problem(self):
        (fl.folds_dir(self.dir) / f"{self.bid}.json").write_text("{not json", encoding="utf-8")
        res = fl.verify_session(self.dir, self.cfg)
        self.assertFalse(res["ok"])

    def test_merge_without_raw_is_a_problem(self):
        self.write(self.items() + wide("three") + [user("again")])
        r2 = fl.apply_fold(self.dir, digest=DIGEST + " round two", cfg=dict(CFG, merge_hint_tokens=10))
        ids = [self.bid, r2.block_id]
        fl.merge_blocks(self.dir, ids, digest=DIGEST + " merged all", cfg=dict(CFG, merge_hint_tokens=10))
        mid = "M0001"
        res = fl.verify_session(self.dir, self.cfg)
        self.assertTrue(res["ok"], res["problems"])
        (fl.folds_dir(self.dir) / f"{mid}.json").unlink()
        res = fl.verify_session(self.dir, self.cfg)
        self.assertFalse(res["ok"])
        self.assertTrue(any(mid in p for p in res["problems"]))

    def test_block_filter_and_unknown_block(self):
        self.write(wide("x") + [user("q")])
        r2 = fl.apply_fold(self.dir, digest=DIGEST + " extra", cfg=self.cfg)
        one = fl.verify_session(self.dir, self.cfg, block=r2.block_id)
        self.assertEqual([b["id"] for b in one["blocks"]], [r2.block_id])
        self.assertTrue(one["ok"])
        bad = fl.verify_session(self.dir, self.cfg, block="B0999")
        self.assertFalse(bad["ok"])
        self.assertTrue(bad["problems"])

    def test_orphan_files_are_warnings(self):
        (fl.folds_dir(self.dir) / "B0042.md").write_text("orphan", encoding="utf-8")
        res = fl.verify_session(self.dir, self.cfg)
        self.assertTrue(res["ok"])
        self.assertTrue(any("B0042" in w for w in res["warnings"]))

    def test_health_reports_problems_only(self):
        self.assertTrue(fl.block_health(self.dir)["ok"])
        (fl.folds_dir(self.dir) / f"{self.bid}.json").unlink()
        self.assertTrue(fl.block_health(self.dir)["ok"])       # raw missing for a fold is a warning, not a problem
        (fl.folds_dir(self.dir) / f"{self.bid}.md").unlink()
        h = fl.block_health(self.dir)
        self.assertFalse(h["ok"])
        self.assertTrue(h["problems"])


class _Base(SessionCase):
    def due(self):
        self.write(turn("a") * 4 + [user("now"), assistant("ok")])
        return dict(self.cfg, budget_tokens=300, gate_max_blocks=0)


class TestAlarms(_Base):
    def test_gate_block_records_an_alarm(self):
        cfg = self.due()
        self.assertIsNotNone(fl.gate_decision(self.dir, "ls", cfg=cfg))
        st = fl.load_state(self.dir)
        self.assertEqual(len(st["alarms"]), 1)
        self.assertEqual(st["alarms"][0]["kind"], "gate")
        self.assertIn("fold budget", st["alarms"][0]["detail"])
        self.assertTrue(st["alarms"][0]["at"])

    def test_ttl_bypass_records_an_alarm(self):
        cfg = dict(self.due(), gate_ttl_s=60)
        fl.gate_decision(self.dir, "ls", cfg=cfg)
        st = fl.load_state(self.dir)
        st["gate_since"] = "2020-01-01T00:00:00Z"
        fl.save_state(self.dir, st)
        self.assertIsNone(fl.gate_decision(self.dir, "ls", cfg=cfg))
        kinds = [a["kind"] for a in fl.load_state(self.dir)["alarms"]]
        self.assertIn("gate_bypass", kinds)

    def test_cap_bypass_records_an_alarm(self):
        cfg = dict(self.due(), gate_max_blocks=1)
        self.assertIsNotNone(fl.gate_decision(self.dir, "ls", cfg=cfg))
        self.assertIsNone(fl.gate_decision(self.dir, "ls", cfg=cfg))
        st = fl.load_state(self.dir)
        self.assertEqual([a["kind"] for a in st["alarms"]], ["gate", "gate_bypass"])
        self.assertIn("cap", st["alarms"][1]["detail"])

    def test_nudge_and_compaction_record_alarms(self):
        cfg = self.due()
        self.assertIsNotNone(fl.maybe_nudge(self.dir, cfg=cfg, event="post_turn"))
        self.assertIsNotNone(fl.compaction_decision(self.dir, cfg=cfg))
        kinds = [a["kind"] for a in fl.load_state(self.dir)["alarms"]]
        self.assertEqual(kinds, ["nudge", "compact_defer"])

    def test_alarms_are_capped(self):
        st = {"alarms": []}
        for i in range(fl.ALARMS_MAX + 5):
            fl._alarm(st, "gate", f"n{i}")
        self.assertEqual(len(st["alarms"]), fl.ALARMS_MAX)
        self.assertEqual(st["alarms"][-1]["detail"], f"n{fl.ALARMS_MAX + 4}")

    def test_alarms_summary(self):
        st = {"alarms": [{"at": "T1", "kind": "gate", "detail": "a"}, {"at": "T2", "kind": "nudge", "detail": "b"},
                         {"at": "T3", "kind": "gate", "detail": "c"}]}
        s = fl.alarms_summary(st, limit=2)
        self.assertEqual(s["total"], 3)
        self.assertEqual(s["by_kind"], {"gate": 2, "nudge": 1})
        self.assertEqual(len(s["recent"]), 2)
        self.assertEqual(s["last"]["detail"], "c")
        self.assertEqual(fl.alarms_summary({})["total"], 0)

    def test_status_data_carries_alarms_and_health(self):
        cfg = self.due()
        fl.gate_decision(self.dir, "ls", cfg=cfg)
        d = fl.status_data(self.dir, cfg=cfg)
        self.assertEqual(d["alarms"]["total"], 1)
        self.assertTrue(d["health"]["ok"])
        text = fl.status_text(self.dir, cfg=cfg)
        self.assertIn("alarms: 1", text)
        self.assertNotIn("health:", text)                 # a healthy stack adds no line
        self.write(turn("a") * 4 + [user("now"), assistant("ok")])
        fl.apply_fold(self.dir, digest=DIGEST, cfg=cfg)
        (fl.folds_dir(self.dir) / "B0001.md").unlink()
        self.assertIn("health:", fl.status_text(self.dir, cfg=cfg))


class TestCli(SessionCase):
    def run_cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = fold.main(["--session", str(self.dir), *args])
        return rc, out.getvalue()

    def test_find_and_verify_cli(self):
        self.write(wide("one") + [user("next")])
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg, at="2026-01-01T00:00:00Z")
        rc, out = self.run_cli("find", "ZEBRA-41")
        self.assertEqual(rc, 0)
        self.assertIn("ZEBRA-41", out)
        rc, out = self.run_cli("find", "ZEBRA-41", "--json")
        data = json.loads(out)
        self.assertTrue(data["hits"])
        rc, out = self.run_cli("verify")
        self.assertEqual(rc, 0)
        self.assertIn("fh-fold verify: OK", out)
        rc, out = self.run_cli("verify", "B0001", "--json")
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out)["ok"])

    def test_verify_cli_returns_one_on_problem(self):
        self.write(wide("one") + [user("next")])
        res = fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg, at="2026-01-01T00:00:00Z")
        (fl.folds_dir(self.dir) / f"{res.block_id}.md").unlink()
        rc, out = self.run_cli("verify")
        self.assertEqual(rc, 1)
        self.assertIn("PROBLEMS FOUND", out)

    def test_find_cli_bad_regex_is_an_error(self):
        self.write(wide("one") + [user("next")])
        rc, out = self.run_cli("find", "([", "--regex")
        self.assertEqual(rc, 1)
        self.assertIn("fh-fold:", out)


FACT_ITEMS = [user("please fix the quokka migration in C:/proj/quokka_store.py"),
              assistant("working", calls=[("call_q", "bash build")]),
              tool("call_q", "build output" + chr(10) + "RuntimeError: quokka exploded badly"),
              note("turn q | context 900 / 256,000 tokens"),
              assistant("done: patched C:/proj/quokka_store.py"),
              user("now do the next thing")]


class TestFacts(SessionCase):
    def fold_with(self, digest):
        fl.write_transcript(fl.transcript_path(self.dir), list(FACT_ITEMS))
        res = fl.apply_fold(self.dir, digest=digest, cfg=self.cfg, at="2026-01-01T00:00:00Z")
        return res.block_id

    def test_split_block_and_index_fact_kinds(self):
        bid = self.fold_with("Fixed the quokka migration in C:/proj/quokka_store.py after RuntimeError.")
        block = [it for it in self.items() if fl.is_block(it)][0]
        digest, index = fl._split_block_content(fl.item_text(block))
        self.assertNotIn(fl.INDEX_HEAD, digest)
        self.assertIn(fl.INDEX_HEAD, index)
        kinds = {f["kind"] for f in fl.index_fact_checks(index)}
        self.assertEqual(kinds, {"request", "path", "error"})
        chk = fl.check_index_facts(digest, index)
        self.assertEqual(chk["missing"], [])
        self.assertEqual(chk["present"], chk["total"])

    def test_digest_mentioning_the_facts_has_no_fact_warning(self):
        bid = self.fold_with("Fixed the quokka migration in C:/proj/quokka_store.py after RuntimeError; next steps noted.")
        res = fl.verify_session(self.dir, self.cfg)
        self.assertTrue(res["ok"])
        self.assertEqual(res["blocks"][0]["warnings"], [])
        self.assertEqual(res["blocks"][0]["facts"]["missing"], [])
        self.assertGreaterEqual(res["blocks"][0]["facts"]["present"], 3)
        self.assertIn("facts ", fl.verify_text(res))

    def test_digest_missing_the_facts_is_warned(self):
        bid = self.fold_with("Some work was done on the task and the result was recorded for later reference.")
        res = fl.verify_session(self.dir, self.cfg)
        self.assertTrue(res["ok"], res["problems"])
        row = res["blocks"][0]
        self.assertLess(row["facts"]["present"], row["facts"]["total"])
        self.assertTrue(any("index fact" in w for w in row["warnings"]), row["warnings"])
        text = fl.verify_text(res)
        self.assertIn(f"facts {row['facts']['present']}/{row['facts']['total']}", text)

    def test_merge_block_has_no_fact_checks(self):
        self.fold_with("Some work was done on the task and the result was recorded for later reference.")
        fl.write_transcript(fl.transcript_path(self.dir), self.items() + list(FACT_ITEMS))
        r2 = fl.apply_fold(self.dir, digest="Second digest about the quokka request and its outcome today.", cfg=self.cfg)
        fl.merge_blocks(self.dir, ["B0001", r2.block_id], digest="Merged digest of both blocks about the quokka task.", cfg=self.cfg)
        res = fl.verify_session(self.dir, self.cfg)
        m = [b for b in res["blocks"] if b["id"] == "M0001"][0]
        self.assertEqual(m["facts"]["total"], 0)
        self.assertFalse(any("index fact" in w for w in m["warnings"]))
