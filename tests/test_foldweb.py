"""Offline tests for Fold telemetry (foldweb.py): synthetic journals, no FreeHand, no network.

The numbers reproduce what the live sessions actually wrote down: a steady ~99% hit, a fold call that misses most
of the prompt, then the ~130-token tail overhead the harness's rewritten turn note leaves on every call.

Run:  python -m unittest discover -s tests -v     (from the add-on folder)
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import foldweb as fw  # noqa: E402

T0 = 1_000_000.0


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def call(i: int, inp: int, cached: int, cost: float = 0.001, turn: int | None = None) -> dict:
    return {"ts": T0 + i, "turn": (i // 2) + 1 if turn is None else turn, "kind": "model_call", "request": i,
            "model": "m", "status": "ok", "input_tokens": inp, "cached_tokens": cached, "output_tokens": 10,
            "reasoning_tokens": 0, "cost_usd": cost, "latency_s": 1.0}


def steady(n: int, inp: int = 100_000, tail: int = 130, start: int = 0) -> list[dict]:
    """n calls at ~99.9% hit: each call resends everything the previous one sent minus the rewritten turn note."""
    rows = []
    for i in range(n):
        cached = inp if i == 0 else rows[-1]["input_tokens"] - tail
        rows.append(call(start + i, inp, cached))
        inp += 50
    return rows


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "log").mkdir()
        (self.dir / ".state").mkdir()
        (self.dir / "folds").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, key: str, rows: list[dict], state: dict | None = None, meta: dict | None = None,
              config: dict | None = None, folded: dict | None = None):
        (self.dir / "log" / "journal.jsonl").write_text(
            "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        (self.dir / "folds" / "state.json").write_text(json.dumps(state or {}), encoding="utf-8")
        (self.dir / ".state" / "meta.json").write_text(json.dumps(meta or {}), encoding="utf-8")
        (self.dir / "config.json").write_text(json.dumps(config or {}), encoding="utf-8")
        if folded is not None:
            (self.dir / "folds" / "config.json").write_text(json.dumps(folded), encoding="utf-8")


class TestCalls(Base):
    def test_reads_only_model_call_rows(self):
        rows = [call(0, 1000, 900, 0.5), {"ts": T0 + 1, "kind": "note", "text": "x"}, "not json",
                call(1, 2000, 0, 0.25)]
        (self.dir / "log" / "journal.jsonl").write_text("\n".join(
            r if isinstance(r, str) else json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        out = fw.calls(self.dir)
        self.assertEqual(len(out), 2)
        self.assertEqual([c["hit"] for c in out], [90.0, 0.0])
        self.assertEqual(out[0]["cost"], 0.5)

    def test_missing_journal_is_empty(self):
        self.assertEqual(fw.calls(self.dir), [])

    def test_zero_input_does_not_divide(self):
        (self.dir / "log" / "journal.jsonl").write_text(json.dumps(call(0, 0, 0)) + "\n", encoding="utf-8")
        self.assertEqual(fw.calls(self.dir)[0]["hit"], 0.0)


class TestFoldStats(Base):
    """The real pattern of the lab session: fold call, a blip two calls later, recovery on the first call."""

    def rows(self):
        rows = steady(7)                                   # turns 1..4, 99.9% hit, tail 130
        rows.append(call(7, 104_000, 103_870, turn=4))     # last call before the fold: ordinary
        rows.append(call(8, 11_582, 3_790, cost=0.002, turn=5))    # the fold call: 32.7%, 7,792 missed
        rows.append(call(9, 12_109, 11_452, cost=0.0001, turn=5))   # +1: 94.6%, overhead 130
        rows.append(call(10, 15_195, 11_980, cost=0.0002, turn=6))
        rows.append(call(11, 18_262, 17_328, cost=0.0002, turn=6))
        rows.append(call(12, 18_888, 16_256, cost=0.0002, turn=7))  # provider blip: overhead 2,006
        rows.append(call(13, 19_823, 18_758, cost=0.0002, turn=7))
        return rows

    def fold(self, rows):
        return {"block": "B0002", "at": iso(rows[8]["ts"]), "items": 162, "tokens": 142_000,
                "digest_chars": 6869, "archive": "folds/B0002.md"}

    def load(self, rows):
        """The same rows as the harness writes them, read back through calls() like the panel does."""
        (self.dir / "log" / "journal.jsonl").write_text(
            "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        return fw.calls(self.dir)

    def test_fold_call_baseline_and_extra(self):
        rows = self.rows()
        rows = self.load(rows)
        st = fw.fold_stats(self.fold(rows), rows)
        self.assertEqual(st["call"], 9)                      # 1-based over model calls
        self.assertEqual(st["turn"], 5)
        self.assertEqual(st["hit"], 32.7)
        self.assertEqual(st["miss"], 11_582 - 3_790)
        self.assertEqual(st["baseline_hit"], 99.8)
        self.assertLess(st["baseline_miss"], 1000)
        self.assertEqual(st["extra_miss"], (11_582 - 3_790) - st["baseline_miss"])
        self.assertGreater(st["extra_cost"], 0.0)
        self.assertLess(st["extra_cost"], 0.01)
        self.assertGreaterEqual(st["tail_allow"], 150)

    def test_recovered_on_first_call_by_tail_overhead(self):
        rows = self.rows()
        rows = self.load(rows)
        st = fw.fold_stats(self.fold(rows), rows)
        self.assertTrue(st["recovered"])
        self.assertEqual(st["recovered_calls"], 1)
        self.assertEqual(st["recovered_turns"], 0)           # same turn: the next call of this turn
        self.assertEqual(st["recovered_overhead"], 130)
        self.assertEqual(st["recovered_hit"], 94.6)
        self.assertEqual(st["tail_overhead"], 130)

    def test_recovers_by_overhead_even_when_hit_cannot_reach_baseline(self):
        # The context shrank from 100K to 3.5K: 130 tokens of rewritten tail is 3.7% of the prompt, so the hit
        # reads 87.7% against a 99.9% baseline. Only the overhead can call that a recovery.
        rows = steady(7)
        rows.append(call(7, 104_000, 103_870, turn=4))
        rows.append(call(8, 3_200, 800, turn=5))
        rows.append(call(9, 3_500, 3_070, turn=5))           # overhead = 3,200 - 3,070 = 130, hit 87.7
        rows = self.load(rows)
        st = fw.fold_stats(self.fold(rows), rows)
        self.assertEqual(rows[9]["input"], 3_500)
        self.assertTrue(st["recovered"])
        self.assertEqual(st["recovered_overhead"], 130)
        self.assertLess(st["recovered_hit"], st["baseline_hit"] - 2)
        self.assertLessEqual(st["tail_overhead"], st["tail_allow"])

    def test_a_blip_on_the_first_call_is_not_a_recovery(self):
        rows = steady(7)
        rows.append(call(7, 104_000, 103_870, turn=4))
        rows.append(call(8, 12_000, 4_000, turn=5))          # fold call, input 12,000
        rows.append(call(9, 12_500, 9_994, turn=5))          # blip: overhead 12,000 - 9,994 = 2,006, hit 80%
        rows.append(call(10, 12_900, 12_370, turn=6))        # normal again: overhead 130
        rows = self.load(rows)
        st = fw.fold_stats(self.fold(rows), rows)
        self.assertEqual(st["recovered_calls"], 2)
        self.assertEqual(st["recovered_turns"], 1)
        self.assertEqual(st["recovered_overhead"], 130)

    def test_not_yet_recovered_when_only_blips_follow(self):
        rows = steady(7)
        rows.append(call(7, 104_000, 103_870, turn=4))
        rows.append(call(8, 12_000, 4_000, turn=5))
        rows.append(call(9, 12_500, 9_994, turn=5))          # blip, overhead 2,006 > allow
        rows = self.load(rows)
        st = fw.fold_stats(self.fold(rows), rows)
        self.assertFalse(st["recovered"])
        self.assertIsNone(st["recovered_calls"])
        self.assertEqual(st["tail_overhead"], 2_006)

    def test_no_call_after_the_fold_is_pending(self):
        rows = steady(7)
        rows.append(call(7, 104_000, 103_870, turn=4))
        rows.append(call(8, 12_000, 4_000, turn=5))          # the fold call is the last call
        rows = self.load(rows)
        st = fw.fold_stats(self.fold(rows), rows)
        self.assertIsNone(st["recovered"])
        self.assertIsNone(st["tail_overhead"])

    def test_fold_after_the_last_call_has_no_row(self):
        rows = steady(7)
        n = len(rows)
        rows = self.load(rows)
        st = fw.fold_stats({"block": "B0003", "at": iso(rows[-1]["ts"] + 60), "items": 5}, rows)
        self.assertIsNone(st["call"])
        self.assertIsNone(st["recovered"])
        self.assertEqual(st["block"], "B0003")

    def test_fold_without_timestamp_or_empty_journal(self):
        self.assertIsNone(fw.fold_stats({"block": "B0001"}, self.load(steady(3)))["call"])
        self.assertIsNone(fw.fold_stats({"block": "B0001", "at": iso(T0)}, [])["call"])


class TestPanel(Base):
    def build(self, rows, folds, **kw):
        state = {"folds": folds, "merges": [{"block": "M0001", "at": iso(T0 + 99)}], "gate_blocks": 2}
        self.write("x", rows, state=state, meta={"turn": 12, "last_context_tokens": 58_000},
                   config={"context_window": 256_000},
                   folded={"enabled": True, "budget_tokens": 12_000, "merge_hint_tokens": 16_000}, **kw)
        return fw.panel("s1", directory=self.dir)

    def test_panel_shape_and_context(self):
        rows = steady(7) + [call(7, 104_000, 103_870, turn=4), call(8, 12_000, 4_000, turn=5),
                            call(9, 12_500, 12_370, turn=6)]
        folds = [{"block": "B0001", "at": iso(rows[8]["ts"]), "items": 170, "tokens": 127_400,
                  "digest_chars": 5461},
                 {"block": "B0002", "at": iso(rows[9]["ts"] + 1), "items": 162, "tokens": 142_000,
                  "digest_chars": 6869}]
        d = self.build(rows, folds)
        self.assertTrue(d["ok"])
        self.assertEqual(d["session"], self.dir.name)
        self.assertEqual(d["folds"], 2)
        self.assertEqual(d["merges"], 1)
        self.assertEqual(d["gate_blocks"], 2)
        self.assertEqual(d["budget_tokens"], 12_000)
        self.assertEqual(d["turn"], 12)
        self.assertEqual(d["model_calls"], len(rows))
        self.assertEqual(d["context"], {"used": 58_000, "window": 256_000, "remaining": 198_000, "pct_left": 77.3})
        self.assertEqual(d["last_fold"]["block"], "B0002")
        self.assertIsNone(d["last_fold"]["call"])            # folded after the last recorded call: pending
        self.assertEqual(d["fold_list"][0]["block"], "B0001")
        self.assertTrue(d["fold_list"][0]["recovered"])

    def test_series_marks_fold_calls_and_is_capped(self):
        rows = steady(7) + [call(7, 104_000, 103_870, turn=4), call(8, 12_000, 4_000, turn=5),
                            call(9, 12_500, 12_370, turn=6)]
        folds = [{"block": "B0001", "at": iso(rows[8]["ts"]), "items": 170, "tokens": 127_400}]
        d = self.build(rows, folds)
        self.assertEqual(len(d["series"]), 10)
        self.assertEqual([s["n"] for s in d["series"] if s["mark"] == "fold"], [9])
        self.assertEqual(d["series_total"], 10)
        many = [call(i, 5000, 4900, turn=i) for i in range(fw.SERIES_CALLS + 15)]
        d2 = self.build(many, [])
        self.assertEqual(len(d2["series"]), fw.SERIES_CALLS)
        self.assertEqual(d2["series"][0]["n"], 16)
        self.assertEqual(d2["series_total"], fw.SERIES_CALLS + 15)

    def test_null_window_has_no_percentage(self):
        rows = steady(3)
        self.write("x", rows, state={}, meta={"turn": 2, "last_context_tokens": 5000}, config={})
        d = fw.panel("s1", directory=self.dir)
        self.assertEqual(d["context"]["window"], 0)
        self.assertIsNone(d["context"]["pct_left"])
        self.assertEqual(d["context"]["remaining"], 0)

    def test_muted_session_and_no_state(self):
        self.write("x", steady(2), state={}, meta={}, config={})
        (self.dir / "folds" / "DISABLED").write_text("why\n", encoding="utf-8")
        d = fw.panel("s1", directory=self.dir)
        self.assertTrue(d["muted"])
        self.assertEqual(d["folds"], 0)
        self.assertIsNone(d["last_fold"])
        self.assertEqual(d["fold_list"], [])

    def test_unknown_or_missing_session(self):
        d = fw.panel("does-not-exist", directory=None)
        self.assertFalse(d["ok"])
        self.assertEqual(d["reason"], "no session")
        self.assertFalse(fw.panel("", directory=None)["ok"])

    def test_fold_stats_isolated_between_consecutive_folds(self):
        rows = steady(7)
        rows.append(call(7, 104_000, 103_870, turn=4))
        rows.append(call(8, 12_000, 4_000, turn=5))          # fold B0001 call
        rows.append(call(9, 12_500, 9_994, turn=5))          # blip right after: overhead 2,006
        rows.append(call(10, 12_900, 12_370, turn=6))        # would be B0001's recovery
        rows.append(call(11, 11_000, 2_000, turn=7))         # fold B0002 call, before B0001 recovered
        rows.append(call(12, 11_300, 10_870, turn=7))        # B0002 recovers at once: overhead 130
        folds = [{"block": "B0001", "at": iso(rows[8]["ts"]), "items": 10, "tokens": 1000},
                 {"block": "B0002", "at": iso(rows[11]["ts"]), "items": 12, "tokens": 1200}]
        d = self.build(rows, folds)
        first, second = d["fold_list"]
        self.assertEqual(first["call"], 9)
        self.assertEqual(first["recovered_calls"], 2)        # the blip, then call 10: before fold B0002
        self.assertEqual(second["call"], 12)
        self.assertEqual(second["recovered_calls"], 1)
        self.assertEqual(second["recovered_overhead"], 130)
        self.assertEqual(second["recovered_hit"], 96.2)


if __name__ == "__main__":
    unittest.main()


class TestPanelRecall(Base):
    def test_history_alarms_and_health(self):
        rows = steady(7) + [call(7, 104_000, 103_870, turn=4), call(8, 12_000, 4_000, turn=5),
                            call(9, 12_500, 12_370, turn=6)]
        state = {"folds": [{"block": "B0001", "at": iso(rows[8]["ts"]), "items": 170, "tokens": 127_400,
                            "digest_chars": 5461, "archive": "folds/B0001.md"}],
                 "merges": [{"block": "M0001", "at": iso(T0 + 99), "merged": ["B0007", "B0008"],
                             "items": 2, "tokens": 3000, "digest_chars": 900, "archive": "folds/M0001.md"}],
                 "alarms": [{"at": iso(T0 + 50), "kind": "gate", "detail": "over the fold budget (12.0K)"},
                            {"at": iso(T0 + 60), "kind": "nudge", "detail": "over the fold budget (12.0K)"}]}
        self.write("x", rows, state=state, meta={"turn": 12, "last_context_tokens": 12_000},
                   config={"context_window": 256_000},
                   folded={"enabled": True, "budget_tokens": 12_000, "merge_hint_tokens": 16_000})
        (self.dir / "folds" / "B0001.md").write_text("archive", encoding="utf-8")
        (self.dir / "folds" / "B0001.json").write_text("{}", encoding="utf-8")
        d = fw.panel("s1", directory=self.dir)
        self.assertTrue(d["ok"])
        self.assertEqual([h["block"] for h in d["history"]], ["B0001", "M0001"])   # chronological
        fold = d["history"][0]
        self.assertEqual(fold["op"], "fold")
        self.assertEqual(fold["chars"], 5461)
        self.assertTrue(fold["recovered"])
        self.assertEqual(fold["baseline_hit"], d["fold_list"][0]["baseline_hit"])
        merge = d["history"][1]
        self.assertEqual(merge["op"], "merge")
        self.assertEqual(merge["ids"], ["B0007", "B0008"])
        self.assertEqual(merge["chars"], 900)
        self.assertEqual(d["alarms"]["total"], 2)
        self.assertEqual(d["alarms"]["by_kind"], {"gate": 1, "nudge": 1})
        self.assertEqual(d["alarms"]["last"]["kind"], "nudge")
        self.assertEqual(d["health"], {"ok": True, "problems": []})

    def test_history_is_capped_and_health_reports_missing_archive(self):
        folds = [{"block": f"B{i:04d}", "at": iso(T0 + i)} for i in range(1, 31)]
        self.write("x", [], state={"folds": folds}, meta={}, config={}, folded={"enabled": True})
        d = fw.panel("s1", directory=self.dir)
        self.assertEqual(len(d["history"]), fw.HISTORY_ROWS)
        self.assertEqual(d["history"][-1]["block"], "B0030")
        self.assertEqual(d["alarms"]["total"], 0)
        self.assertTrue(d["health"]["ok"])

    def test_old_state_without_alarms_still_panels(self):
        self.write("x", [], state={"folds": []}, meta={}, config={}, folded={"enabled": True})
        d = fw.panel("s1", directory=self.dir)
        self.assertEqual(d["alarms"], {"total": 0, "by_kind": {}, "recent": [], "last": None})
        self.assertEqual(d["history"], [])


class TestPanelState(Base):
    def _block(self, bid: str = "B0001") -> dict:
        return {"role": "user", "content": f"[fold block {bid}] folded 3 items · transcript items 0–2 · "
                f"~1.0K tokens est. · 2026-01-01T00:00:00Z · archive: folds/{bid}.md" + chr(10) + chr(10) + "digest text " * 40}

    def test_cache_state_follows_the_last_call(self):
        self.write("x", steady(5), state={}, meta={}, config={}, folded={"enabled": True})
        d = fw.panel("s1", directory=self.dir)
        self.assertEqual(d["cache"]["state"], "warm")
        self.assertGreater(d["cache"]["hit"], 80)
        self.assertEqual(d["cache"]["calls"], 5)
        self.write("x", steady(5) + [call(5, 100_000, 40_000)], state={}, meta={}, config={},
                   folded={"enabled": True})
        d = fw.panel("s1", directory=self.dir)
        self.assertEqual(d["cache"]["state"], "cool")
        self.assertAlmostEqual(d["cache"]["hit"], 40.0)
        self.write("x", steady(5) + [call(5, 100_000, 10_000)], state={}, meta={}, config={},
                   folded={"enabled": True})
        d = fw.panel("s1", directory=self.dir)
        self.assertEqual(d["cache"]["state"], "cold")
        self.write("x", [], state={}, meta={}, config={}, folded={"enabled": True})
        d = fw.panel("s1", directory=self.dir)
        self.assertEqual(d["cache"]["state"], "cold")
        self.assertIsNone(d["cache"]["hit"])

    def test_savings_counts_blocks_in_the_stack(self):
        import foldlib as fl
        items = [self._block(), {"role": "user", "content": "next"}]
        fl.write_transcript(self.dir / "transcript.json", items)
        block_chars = fl.item_chars(items[0])
        state = {"folds": [{"block": "B0001", "at": iso(T0 + 10), "tokens": 50_000, "digest_chars": 2000}]}
        self.write("x", [], state=state, meta={}, config={},
                   folded={"enabled": True, "chars_per_token": 4.0})
        d = fw.panel("s1", directory=self.dir)
        s = d["savings"]
        stack = int(round(block_chars / 4.0))
        self.assertEqual(s["folded_tokens"], 50_000)
        self.assertEqual(s["stack_tokens"], stack)
        self.assertEqual(s["saved_tokens"], 50_000 - stack)
        self.assertEqual(s["saved_pct"], round(100.0 * (50_000 - stack) / 50_000, 1))
        self.assertEqual(s["compaction_est_tokens"], 5_000)
        self.assertEqual(s["vs_compaction_tokens"], 5_000 - stack)
        fl.write_transcript(self.dir / "transcript.json", [{"role": "user", "content": "no blocks yet"}])
        d = fw.panel("s1", directory=self.dir)
        self.assertEqual(d["savings"]["folded_tokens"], 0)
        self.assertEqual(d["savings"]["saved_tokens"], 0)

    def test_slow_recovery_raises_one_alarm(self):
        rows = steady(6) + [call(6, 104_000, 103_870, turn=4), call(7, 60_000, 500, turn=5),
                            call(8, 60_000, 500), call(9, 60_000, 500), call(10, 60_000, 59_900)]
        state = {"folds": [{"block": "B0001", "at": iso(rows[6]["ts"]), "items": 10, "tokens": 50_000,
                            "digest_chars": 2000, "archive": "folds/B0001.md"}]}
        self.write("x", rows, state=state, meta={}, config={}, folded={"enabled": True})
        d = fw.panel("s1", directory=self.dir)
        f = d["fold_list"][0]
        self.assertTrue(f["recovered"])
        self.assertEqual(f["recovered_calls"], 4)
        saved = json.loads((self.dir / "folds" / "state.json").read_text(encoding="utf-8"))
        self.assertEqual([a["kind"] for a in saved.get("alarms", [])].count("slow_recovery"), 1)
        self.assertEqual(saved.get("recovery_alarmed"), ["B0001"])
        self.assertEqual(d["alarms"]["by_kind"].get("slow_recovery"), 1)
        d2 = fw.panel("s1", directory=self.dir)
        saved2 = json.loads((self.dir / "folds" / "state.json").read_text(encoding="utf-8"))
        self.assertEqual([a["kind"] for a in saved2["alarms"]].count("slow_recovery"), 1)
        self.assertEqual(d2["alarms"]["by_kind"].get("slow_recovery"), 1)

    def test_fast_recovery_raises_no_alarm(self):
        rows = steady(6) + [call(6, 104_000, 103_870, turn=4), call(7, 12_000, 4_000, turn=5),
                            call(8, 12_500, 12_370, turn=6)]
        state = {"folds": [{"block": "B0001", "at": iso(rows[6]["ts"]), "items": 10, "tokens": 50_000,
                            "digest_chars": 2000, "archive": "folds/B0001.md"}]}
        self.write("x", rows, state=state, meta={}, config={}, folded={"enabled": True})
        d = fw.panel("s1", directory=self.dir)
        self.assertNotIn("slow_recovery", d["alarms"].get("by_kind", {}))
