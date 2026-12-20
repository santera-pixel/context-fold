"""Hook process tests: run hook.py the way the harness does (subprocess, JSON event on stdin)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import foldlib as fl  # noqa: E402

HOOK = str(ROOT / "hook.py")


class HookCase(unittest.TestCase):
    def setUp(self):
        self.session = fl.freehand_home() / "sessions" / ("test-hook-" + uuid.uuid4().hex[:10])
        (self.session / "folds").mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.session, True)

    def due_session(self):
        (self.session / "folds" / "config.json").write_text(json.dumps({"budget_tokens": 500}), encoding="utf-8")
        items = []
        for n in range(4):
            items.append({"role": "user", "content": f"request {n}: " + ("word " * 200)})
            items.append({"role": "assistant", "content": "done " * 100})
        items.append({"role": "user", "content": "current request"})
        fl.write_transcript(fl.transcript_path(self.session), items)

    def run_hook(self, event, payload=None, env_extra=None, hook=HOOK):
        env = dict(os.environ)
        env.pop("FH_FOLD_GATE", None)
        env.pop("FH_FOLD_BIN", None)
        if env_extra:
            env.update(env_extra)
        data = dict({"session": self.session.name, "event": event}, **(payload or {}))
        return subprocess.run([sys.executable, hook, event], input=json.dumps(data),
                              capture_output=True, text=True, env=env)

    def test_gate_blocks_when_due(self):
        self.due_session()
        r = self.run_hook("pre_bash", {"command": "echo hi"}, {"FH_FOLD_BIN": HOOK})
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("your command was NOT run", r.stderr)

    def test_pre_bash_fails_open_without_fh_fold(self):
        self.due_session()
        r = self.run_hook("pre_bash", {"command": "echo hi"},
                          {"FH_FOLD_BIN": str(self.session / "no-such-fh-fold"), "PATH": ""})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_compaction_fails_open_without_fh_fold(self):
        self.due_session()
        r = self.run_hook("before_compaction", {},
                          {"FH_FOLD_BIN": str(self.session / "no-such-fh-fold"), "PATH": ""})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_kill_switch_env(self):
        self.due_session()
        r = self.run_hook("pre_bash", {"command": "echo hi"}, {"FH_FOLD_BIN": HOOK, "FH_FOLD_GATE": "0"})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_broken_foldlib_fails_open(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        broken = Path(td.name) / "hook.py"
        broken.write_text((ROOT / "hook.py").read_text(encoding="utf-8"), encoding="utf-8")
        (Path(td.name) / "foldlib.py").write_text("this is not python at all ((\n", encoding="utf-8")
        r = self.run_hook("pre_bash", {"command": "echo hi"}, {"FH_FOLD_BIN": HOOK}, hook=str(broken))
        self.assertEqual(r.returncode, 0, r.stderr)
