"""Offline tests for Context Fold 0.6.0: raw copies, restore, undo, locked atomic apply.

Run:  python -m unittest discover -s tests -v     (from the add-on folder)
"""
from __future__ import annotations

import json
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_foldlib import SessionCase, CFG, DIGEST, turn, user, note, assistant, tool  # noqa: E402
import foldlib as fl  # noqa: E402

DIGEST2 = ("Second pass: folded the follow-up turns. Files: C:/x/gamma.py. Decisions: restore keeps raw copies. "
           "Open: nothing.")


class RestoreCase(SessionCase):
    def fold(self, items=None, digest=DIGEST):
        if items is not None:
            self.write(items)
        return fl.apply_fold(self.dir, digest=digest, cfg=self.cfg)

    def three_turns(self):
        return turn("a") + turn("b") + turn("c")

    def fold_twice(self):
        self.write(turn("a") + turn("b") + turn("c"))
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)          # B0001, residue = turn c
        self.write(self.items() + turn("d"))
        fl.apply_fold(self.dir, digest=DIGEST2, cfg=self.cfg)         # B0002, stack = B0001, B0002
        return self.items()


class TestRoundTrip(RestoreCase):
    def test_fold_then_restore_is_exact(self):
        original = self.three_turns()
        self.write(original)
        res = fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)
        self.assertEqual(res.block_id, "B0001")
        self.assertTrue((self.dir / "folds" / "B0001.json").exists())
        self.assertEqual(res.stats.get("raw"), "folds/B0001.json")
        self.assertTrue(self.items()[0]["content"].startswith("[fold block B0001] folded 10 items"))
        back = fl.restore_block(self.dir, "B0001")
        self.assertEqual(back.expanded, ["B0001"])
        self.assertEqual(self.items(), original)
        self.assertIn("restored B0001", back.receipt)
        st = fl.load_state(self.dir)
        self.assertEqual(len(st["restores"]), 1)
        self.assertEqual(st["restores"][0]["block"], "B0001")
        self.assertEqual([h["op"] for h in st["history"]], ["fold", "restore"])

    def test_raw_copy_shape(self):
        self.write(self.three_turns())
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)
        raw = json.loads((self.dir / "folds" / "B0001.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["version"], 1)
        self.assertEqual(raw["kind"], "fold")
        self.assertEqual(raw["block"], "B0001")
        self.assertEqual(raw["items"], turn("a") + turn("b"))

    def test_dry_run_writes_nothing(self):
        self.write(self.three_turns())
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)
        before = self.items()
        res = fl.restore_block(self.dir, "B0001", dry_run=True)
        self.assertIn("DRY RUN", res.receipt)
        self.assertEqual(res.expanded, ["B0001"])
        self.assertEqual(self.items(), before)
        self.assertEqual(fl.load_state(self.dir).get("restores"), [])

    def test_unknown_block(self):
        self.write(self.three_turns())
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)
        with self.assertRaises(fl.FoldError) as cm:
            fl.restore_block(self.dir, "B0099")
        self.assertIn("no such block", str(cm.exception))

    def test_no_raw_copy_is_refused(self):
        self.write(self.three_turns())
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)
        (self.dir / "folds" / "B0001.json").unlink()
        before = self.items()
        with self.assertRaises(fl.FoldError) as cm:
            fl.restore_block(self.dir, "B0001")
        msg = str(cm.exception)
        self.assertIn("no raw copy", msg)
        self.assertIn("folds/B0001.md", msg)
        self.assertEqual(self.items(), before)

    def test_corrupt_raw_copy_is_refused(self):
        self.write(self.three_turns())
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)
        (self.dir / "folds" / "B0001.json").write_text("{not json", encoding="utf-8")
        with self.assertRaises(fl.FoldError) as cm:
            fl.restore_block(self.dir, "B0001")
        self.assertIn("unreadable", str(cm.exception))
        self.assertEqual(fl.block_id(self.items()[0]), "B0001")

    def test_pre_060_block_without_raw_and_state_defaults(self):
        self.write(self.three_turns())
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)
        (self.dir / "folds" / "B0001.json").unlink()
        self.assertIsNone(fl.undo_candidate(self.dir, self.items()))
        with self.assertRaises(fl.FoldError) as cm:
            fl.undo_last(self.dir)
        self.assertIn("nothing to undo", str(cm.exception))


class TestMergeRestore(RestoreCase):
    def test_merge_restore_puts_blocks_back(self):
        self.fold_twice()
        before_merge = self.items()
        self.assertEqual([fl.block_id(it) for it in before_merge if fl.is_block(it)], ["B0001", "B0002"])
        fl.merge_blocks(self.dir, ["B0001", "B0002"], digest=DIGEST2, cfg=self.cfg)
        self.assertEqual(fl.block_id(self.items()[0]), "M0001")
        res = fl.restore_block(self.dir, "M0001")
        self.assertEqual(res.expanded, ["M0001"])
        self.assertEqual(self.items(), before_merge)

    def test_restore_block_inside_merge_unwraps_merge_first(self):
        self.fold_twice()
        original_first = turn("a") + turn("b")
        fl.merge_blocks(self.dir, ["B0001", "B0002"], digest=DIGEST2, cfg=self.cfg)
        res = fl.restore_block(self.dir, "b0001")
        self.assertEqual(res.expanded, ["M0001", "B0001"])
        items = self.items()
        self.assertEqual(items[:len(original_first)], original_first)
        blocks = [fl.block_id(it) for it in items if fl.is_block(it)]
        self.assertEqual(blocks, ["B0002"])

    def test_nested_merge_unwrap(self):
        self.write(turn("a") + turn("b") + turn("c"))
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)                 # B0001
        self.write(self.items() + turn("d"))
        fl.apply_fold(self.dir, digest=DIGEST2, cfg=self.cfg)                # B0002
        self.write(self.items() + turn("e"))
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)                 # B0003 (stack B1,B2,B3)
        fl.merge_blocks(self.dir, ["B0001", "B0002"], digest=DIGEST2, cfg=self.cfg)   # M0001
        fl.merge_blocks(self.dir, ["M0001", "B0003"], digest=DIGEST2, cfg=self.cfg)   # M0002
        self.assertEqual([fl.block_id(it) for it in self.items() if fl.is_block(it)], ["M0002"])
        res = fl.restore_block(self.dir, "B0002")
        self.assertEqual(res.expanded, ["M0002", "M0001", "B0002"])
        items = self.items()
        self.assertEqual([fl.block_id(it) for it in items if fl.is_block(it)], ["B0001", "B0003"])
        self.assertEqual(fl.block_id(items[0]), "B0001")
        self.assertEqual(items[1:6], turn("c"))


class TestUndo(RestoreCase):
    def test_undo_one_fold(self):
        original = turn("a") + turn("b")
        self.write(original)
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)
        res = fl.undo_last(self.dir)
        self.assertIn("undid the last fold step", res.receipt)
        self.assertEqual(self.items(), original)

    def test_undo_walks_back_through_merge_and_folds(self):
        self.fold_twice()
        after_two = self.items()
        fl.merge_blocks(self.dir, ["B0001", "B0002"], digest=DIGEST2, cfg=self.cfg)
        r1 = fl.undo_last(self.dir)
        self.assertEqual(r1.block_id, "M0001")
        self.assertEqual(self.items(), after_two)
        r2 = fl.undo_last(self.dir)
        self.assertEqual(r2.block_id, "B0002")
        self.assertEqual([fl.block_id(it) for it in self.items() if fl.is_block(it)], ["B0001"])
        r3 = fl.undo_last(self.dir)
        self.assertEqual(r3.block_id, "B0001")
        self.assertEqual(self.items(), turn("a") + turn("b") + turn("c") + turn("d"))

    def test_undo_dry_run(self):
        self.write(turn("a") + turn("b"))
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)
        before = self.items()
        res = fl.undo_last(self.dir, dry_run=True)
        self.assertIn("undo would restore", res.receipt)
        self.assertEqual(self.items(), before)

    def test_stale_history_falls_back_to_last_raw_block(self):
        self.fold_twice()
        st = fl.load_state(self.dir)
        st["history"] = [{"op": "fold", "block": "B0099", "at": "gone"}]
        fl.save_state(self.dir, st)
        self.assertEqual(fl.undo_candidate(self.dir, self.items()), "B0002")

    def test_empty_history_uses_last_block_with_raw(self):
        self.fold_twice()
        st = fl.load_state(self.dir)
        st["history"] = []
        fl.save_state(self.dir, st)
        self.assertEqual(fl.undo_candidate(self.dir, self.items()), "B0002")

    def test_merged_away_step_is_skipped(self):
        self.fold_twice()
        fl.merge_blocks(self.dir, ["B0001", "B0002"], digest=DIGEST2, cfg=self.cfg)
        st = fl.load_state(self.dir)
        st["history"] = [h for h in st["history"] if h.get("op") != "merge"]
        fl.save_state(self.dir, st)
        self.assertEqual(fl.undo_candidate(self.dir, self.items()), "M0001")


class TestAtomicity(RestoreCase):
    def test_history_records_fold_and_merge(self):
        self.fold_twice()
        fl.merge_blocks(self.dir, ["B0001", "B0002"], digest=DIGEST2, cfg=self.cfg)
        hist = fl.load_state(self.dir)["history"]
        self.assertEqual([(h["op"], h["block"]) for h in hist],
                         [("fold", "B0001"), ("fold", "B0002"), ("merge", "M0001")])

    def test_transcript_changed_while_folding_is_refused(self):
        items = turn("a") + turn("b")
        self.write(items)
        real_load = fl.load_transcript
        calls = {"n": 0}

        def racing_load(path):
            data = real_load(path)
            calls["n"] += 1
            if calls["n"] == 1:
                return data
            return data[0], data[1] + [note("appended while folding")]

        with mock.patch.object(fl, "load_transcript", side_effect=racing_load):
            with self.assertRaises(fl.FoldError) as cm:
                fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)
        self.assertIn("changed while folding", str(cm.exception))
        self.assertEqual(self.items(), items)
        self.assertEqual(fl.load_state(self.dir)["folds"], [])

    def test_crash_before_transcript_write_leaves_transcript_intact(self):
        items = turn("a") + turn("b")
        self.write(items)
        with mock.patch.object(fl, "write_transcript", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)
        self.assertEqual(self.items(), items)
        self.assertEqual(fl.load_state(self.dir)["folds"], [])
        self.assertEqual(fl.load_state(self.dir)["history"], [])
        res = fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)
        self.assertEqual(res.block_id, "B0001")

    def test_crash_after_transcript_write_is_recoverable(self):
        original = turn("a") + turn("b")
        self.write(original)
        with mock.patch.object(fl, "save_state", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)
        self.assertEqual(fl.block_id(self.items()[0]), "B0001")
        self.assertEqual(fl.load_state(self.dir)["history"], [])
        self.assertEqual(fl.undo_candidate(self.dir, self.items()), "B0001")
        res = fl.undo_last(self.dir)
        self.assertEqual(res.block_id, "B0001")
        self.assertEqual(self.items(), original)

    def test_restore_crash_after_transcript_write_keeps_restored_items(self):
        original = turn("a") + turn("b")
        self.write(original)
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)
        with mock.patch.object(fl, "save_state", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                fl.restore_block(self.dir, "B0001")
        self.assertEqual(self.items(), original)

    def test_lock_is_exclusive(self):
        self.write(turn("a") + turn("b"))
        errors = []

        def holder():
            with fl.session_lock(self.dir, timeout=5.0):
                try:
                    with fl.session_lock(self.dir, timeout=0.25):
                        errors.append("second lock acquired")
                except fl.FoldError as exc:
                    errors.append(str(exc))

        t = threading.Thread(target=holder)
        t.start()
        t.join()
        self.assertEqual(len(errors), 1)
        self.assertIn("another fh-fold operation is writing this session", errors[0])
        with fl.session_lock(self.dir, timeout=1.0):
            pass

    def test_restore_takes_the_lock(self):
        self.write(turn("a") + turn("b"))
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)
        seen = []
        real = fl.session_lock

        def spy(session_dir, timeout=15.0):
            seen.append(True)
            return real(session_dir, timeout=timeout)

        with mock.patch.object(fl, "session_lock", side_effect=spy):
            fl.restore_block(self.dir, "B0001")
        self.assertTrue(seen)

    def test_status_reports_can_undo(self):
        self.write(turn("a") + turn("b"))
        self.assertIsNone(fl.status_data(self.dir, self.cfg)["can_undo"])
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)
        d = fl.status_data(self.dir, self.cfg)
        self.assertEqual(d["can_undo"], "B0001")
        self.assertIn("fh-fold undo restores B0001", fl.status_text(self.dir, self.cfg))


if __name__ == "__main__":
    unittest.main()
