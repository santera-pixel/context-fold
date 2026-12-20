"""Offline tests for Context Fold 0.9.0: block ids are never reused, and the soak tool runs clean.

Run:  python -m unittest discover -s tests -v     (from the add-on folder)
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_foldlib import SessionCase, CFG, DIGEST, turn  # noqa: E402
from test_restore import DIGEST2  # noqa: E402
import foldlib as fl  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


class TestIdReuse(SessionCase):
    def fold(self, digest=DIGEST):
        return fl.apply_fold(self.dir, digest=digest, cfg=self.cfg)

    def test_fold_after_restore_does_not_reuse_the_id(self):
        self.write(turn("a") + turn("b") + turn("c"))
        first = self.fold()
        self.assertEqual(first.block_id, "B0001")
        old_md = (self.dir / "folds" / "B0001.md").read_text(encoding="utf-8")
        old_raw = (self.dir / "folds" / "B0001.json").read_bytes()
        fl.restore_block(self.dir, "B0001")
        self.write(self.items() + turn("d"))
        second = self.fold(DIGEST2)
        self.assertEqual(second.block_id, "B0002")
        self.assertEqual((self.dir / "folds" / "B0001.md").read_text(encoding="utf-8"), old_md)
        self.assertEqual((self.dir / "folds" / "B0001.json").read_bytes(), old_raw)
        self.assertTrue((self.dir / "folds" / "B0002.md").exists())
        self.assertEqual(fl.find_in_session(self.dir, "request a:")["hits"][0]["block"], "B0001")
        res = fl.verify_session(self.dir, self.cfg)
        self.assertTrue(res["ok"], res["problems"])
        self.assertEqual([b["id"] for b in res["blocks"]], ["B0002"])

    def test_merge_after_undo_does_not_reuse_the_id(self):
        self.write(turn("a") + turn("b") + turn("c"))
        self.fold()
        self.write(self.items() + turn("d"))
        self.fold(DIGEST2)
        fl.merge_blocks(self.dir, ["B0001", "B0002"], digest="Merged: " + DIGEST, cfg=self.cfg)
        old_md = (self.dir / "folds" / "M0001.md").read_text(encoding="utf-8")
        fl.undo_last(self.dir)
        self.assertEqual([fl.block_id(it) for it in self.items() if fl.is_block(it)], ["B0001", "B0002"])
        again = fl.merge_blocks(self.dir, ["B0001", "B0002"], digest="Merged again: " + DIGEST, cfg=self.cfg)
        self.assertEqual(again.block_id, "M0002")
        self.assertEqual((self.dir / "folds" / "M0001.md").read_text(encoding="utf-8"), old_md)
        self.assertTrue(fl.verify_session(self.dir, self.cfg)["ok"])

    def test_used_ids_and_status_next_block(self):
        self.write(turn("a") + turn("b"))
        self.fold()
        fl.restore_block(self.dir, "B0001")
        self.assertEqual(fl.used_ids(self.dir)["B"], 1)
        self.assertEqual(fl.next_fold_id(self.dir), "B0002")
        st = fl.status_data(self.dir, self.cfg)
        self.assertEqual(st["next_block"], "B0002")


class TestSoakTool(unittest.TestCase):
    def test_soak_runs_clean(self):
        path = ROOT / "tools" / "soak.py"
        spec = importlib.util.spec_from_file_location("fold_soak", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = mod.main(["--cycles", "12", "--seed", "5"])
        self.assertEqual(code, 0, buf.getvalue())
        self.assertIn("SOAK OK", buf.getvalue())


if __name__ == "__main__":
    unittest.main()


class TestSoakCopy(SessionCase):
    def test_copy_of_a_real_session_restores_and_stays_clean(self):
        self.write(turn("a") + turn("b") + turn("c"))
        fl.apply_fold(self.dir, digest=DIGEST, cfg=self.cfg)
        path = ROOT / "tools" / "soak.py"
        spec = importlib.util.spec_from_file_location("fold_soak_copy", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = mod.main(["--copy-of", str(self.dir), "--cycles", "6", "--seed", "3"])
        out = buf.getvalue()
        self.assertEqual(code, 0, out)
        self.assertIn("real restore ok", out)
        self.assertIn("SOAK OK", out)
