"""Tests for corebridge: the three runtime wrappers, the prompt.md guard, integration detection and selftest.

The unit tests use stand-in modules (no FreeHand needed). TestRealFreeHand adds a live check when the real
`freehand` package is importable (it is, inside the FreeHand tool python): registry() loads the add-on, the wrappers
land on the real modules, and a real hooks.attach + Agent.compact_context run the real hook subprocess.

Run:  python -m unittest discover -s tests -v     (from the add-on folder)
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import corebridge as cb  # noqa: E402
import foldlib as fl  # noqa: E402

FRESH_CAPS = "<capabilities>\n- CLI new: a thing that was added\n- CLI kept: unchanged\n</capabilities>"
OLD_CAPS = "<capabilities>\n- CLI old: a thing that was removed\n- CLI kept: unchanged\n</capabilities>"


class FakeSession:
    def __init__(self, fresh=FRESH_CAPS, retire=1):
        self.fresh = fresh
        self.retire = retire

    def capabilities(self, cwd, project=True):
        return self.fresh

    def refresh_capabilities(self, d, cwd, project=True):     # the stock shape that rewrites prompt.md
        p = Path(d) / "prompt.md"
        p.write_bytes((p.read_text(encoding="utf-8") + "\nrewritten\n").encode("utf-8"))
        return True


class FakeAgent:
    def __init__(self):
        self.items = []
        self.log = []
        self.before_compaction_hook = None
        self.journaled = []

    def append_note(self, text):
        self.log.append(("note", text))

    def save_transcript(self):
        self.log.append(("save",))

    def journal(self, kind, **fields):
        self.journaled.append((kind, fields))


class BridgeCase(unittest.TestCase):
    def setUp(self):
        cb._state.update({"installed": False, "wrappers": {}, "errors": [], "freehand": ""})
        cb._agents.clear()
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.d = Path(self.td.name) / "sess-1"
        self.d.mkdir()

    def make_prompt(self, caps=OLD_CAPS):
        (self.d / "prompt.md").write_text("<prompt>head</prompt>\n\n" + caps + "\n", encoding="utf-8", newline="")
        return (self.d / "prompt.md").read_bytes()


class TestCapabilityNote(BridgeCase):
    def test_note_lists_added_and_removed_and_no_rewrite(self):
        before = self.make_prompt()
        mod = FakeSession()
        self.assertTrue(cb._wrap_refresh_capabilities(mod))
        agent = FakeAgent()
        cb._remember(agent, self.d)
        self.assertIs(mod.refresh_capabilities(self.d, Path(self.td.name), True), False)
        self.assertEqual((self.d / "prompt.md").read_bytes(), before, "prompt.md must stay byte-identical")
        kinds = [e[0] for e in agent.log]
        self.assertEqual(kinds, ["note", "save"])
        note = agent.log[0][1]
        self.assertIn("- CLI new: a thing that was added", note)
        self.assertIn("- CLI old: a thing that was removed", note)
        self.assertEqual(agent.journaled[0][0], "capabilities_note")

    def test_unchanged_capabilities_nothing_happens(self):
        before = self.make_prompt(FRESH_CAPS)
        mod = FakeSession()
        cb._wrap_refresh_capabilities(mod)
        agent = FakeAgent()
        cb._remember(agent, self.d)
        self.assertIs(mod.refresh_capabilities(self.d, Path(self.td.name), True), False)
        self.assertEqual(agent.log, [])
        self.assertEqual((self.d / "prompt.md").read_bytes(), before)

    def test_without_agent_note_goes_to_transcript(self):
        before = self.make_prompt()
        fl.write_transcript(fl.transcript_path(self.d), [{"role": "user", "content": "hi"}])
        mod = FakeSession()
        cb._wrap_refresh_capabilities(mod)
        mod.refresh_capabilities(self.d, Path(self.td.name), True)
        _, items = fl.load_transcript(fl.transcript_path(self.d))
        self.assertEqual(len(items), 2)
        self.assertIn("capabilities changed", items[-1]["content"])
        self.assertEqual((self.d / "prompt.md").read_bytes(), before)

    def test_no_prompt_file_returns_false(self):
        mod = FakeSession()
        cb._wrap_refresh_capabilities(mod)
        self.assertIs(mod.refresh_capabilities(self.d, Path(self.td.name), True), False)

    def test_double_wrap_is_idempotent(self):
        mod = FakeSession()
        self.assertTrue(cb._wrap_refresh_capabilities(mod))
        first = mod.refresh_capabilities
        self.assertTrue(cb._wrap_refresh_capabilities(mod), "already wrapped counts as installed")
        self.assertIs(mod.refresh_capabilities, first)

    def test_capabilities_error_fails_open_without_rewrite(self):
        before = self.make_prompt()

        class Broken(FakeSession):
            def capabilities(self, cwd, project=True):
                raise RuntimeError("boom")

        mod = Broken()
        cb._wrap_refresh_capabilities(mod)
        self.assertIs(mod.refresh_capabilities(self.d, Path(self.td.name), True), False)
        self.assertEqual((self.d / "prompt.md").read_bytes(), before)

    def test_wrong_signature_not_wrapped(self):
        class Other:
            def refresh_capabilities(self, path):
                return False

        mod = Other()
        self.assertFalse(cb._wrap_refresh_capabilities(mod))


class TestAttach(BridgeCase):
    def test_attach_adds_hook_and_remembers_agent(self):
        calls = []

        class Hooks:
            def run_event(self, event, payload, cwd=None, blocking=False):
                calls.append((event, payload, blocking))
                return None

            def attach(self, agent, session_dir, cwd):
                agent.attached = True

        mod = Hooks()
        self.assertTrue(cb._wrap_attach(mod))
        agent = FakeAgent()
        mod.attach(agent, self.d, Path(self.td.name))
        self.assertTrue(agent.attached)
        self.assertIs(cb._agent_for(self.d), agent)
        self.assertIsNotNone(agent.before_compaction_hook)
        self.assertIsNone(agent.before_compaction_hook(500, 400))
        ev, payload, blocking = calls[-1]
        self.assertEqual(ev, "before_compaction")
        self.assertEqual(payload["session"], "sess-1")
        self.assertEqual((payload["tokens"], payload["limit"]), (500, 400))
        self.assertTrue(blocking)

    def test_existing_hook_kept(self):
        class Hooks:
            def run_event(self, *a, **k):
                return None

            def attach(self, agent, session_dir, cwd):
                pass

        mod = Hooks()
        cb._wrap_attach(mod)
        agent = FakeAgent()
        mine = lambda t, l: "mine"
        agent.before_compaction_hook = mine
        mod.attach(agent, self.d, Path(self.td.name))
        self.assertIs(agent.before_compaction_hook, mine)

    def test_attach_failure_in_hook_wiring_does_not_break_attach(self):
        class Hooks:
            def run_event(self, *a, **k):
                return None

            def attach(self, agent, session_dir, cwd):
                raise RuntimeError("stock attach failed")

        mod = Hooks()
        cb._wrap_attach(mod)
        with self.assertRaises(RuntimeError):
            mod.attach(FakeAgent(), self.d, Path(self.td.name))


class FakeCompaction:
    @staticmethod
    def settings(cfg):
        return {"enabled": True, "threshold_tokens": 100, "keep_recent_tokens": 10}

    @staticmethod
    def context_tokens(agent):
        return agent.tokens

    @staticmethod
    def threshold(cfg, resolved):
        return resolved.get("threshold_tokens")


class FakeOrigAgent:
    def __init__(self):
        self.cfg = {}
        self.tokens = 50
        self.h = None
        self.log = []
        self.before_compaction_hook = None
        self.orig_calls = 0

    def append_note(self, text):
        self.log.append(("note", text))

    def save_transcript(self):
        self.log.append(("save",))

    def journal(self, kind, **fields):
        self.log.append(("journal", kind, fields))

    def compact_context(self, *, force=False):
        self.orig_calls += 1
        return "compacted"


ORIG_COMPACT_CONTEXT = FakeOrigAgent.compact_context


def fresh_agent_cls():
    """A new class each time: wrapping replaces the class attribute, so tests must not share one class."""
    return type("FreshAgent", (FakeOrigAgent,), {"compact_context": ORIG_COMPACT_CONTEXT})


class TestCompactContext(BridgeCase):
    def setUp(self):
        super().setUp()
        self.agent_mod = SimpleNamespace(Agent=fresh_agent_cls())
        self.assertTrue(cb._wrap_compact_context(self.agent_mod, FakeCompaction))

    def agent(self, tokens, hook, cls=None):
        a = (cls or self.agent_mod.Agent)()
        a.tokens = tokens
        a.h = self.d
        a.before_compaction_hook = hook
        return a

    def test_over_threshold_with_note_defers(self):
        note = "[harness] context compaction was deferred: fold now"
        a = self.agent(500, lambda t, l: note)
        self.assertIs(a.compact_context(), False)
        self.assertEqual(a.orig_calls, 0, "stock compaction must not run")
        self.assertEqual([e[0] for e in a.log], ["note", "save", "journal"])
        self.assertEqual(a.log[-1][1], "compaction_deferred")
        self.assertEqual(a.log[-1][2], {"tokens": 500, "limit": 100, "note_chars": len(note)})

    def test_force_always_compacts(self):
        a = self.agent(500, lambda t, l: "[harness] context compaction was deferred: fold now")
        self.assertEqual(a.compact_context(force=True), "compacted")
        self.assertEqual((a.orig_calls, a.log), (1, []))

    def test_silent_hook_compacts(self):
        a = self.agent(500, lambda t, l: None)
        self.assertEqual(a.compact_context(), "compacted")
        self.assertEqual(a.orig_calls, 1)

    def test_error_string_from_hook_is_not_a_note(self):
        a = self.agent(500, lambda t, l: "hook timed out after 30s")
        self.assertEqual(a.compact_context(), "compacted")
        self.assertEqual(a.orig_calls, 1)

    def test_raising_hook_compacts(self):
        def boom(t, l):
            raise RuntimeError("x")
        a = self.agent(500, boom)
        self.assertEqual(a.compact_context(), "compacted")
        self.assertEqual(a.orig_calls, 1)

    def test_under_threshold_compacts_as_stock(self):
        a = self.agent(50, lambda t, l: "[harness] should not be asked")
        self.assertEqual(a.compact_context(), "compacted")
        self.assertEqual((a.orig_calls, a.log), (1, []))

    def test_no_hook_uses_foldlib_fallback(self):
        items = []
        for n in range(6):
            items.append({"role": "user", "content": f"request {n}: " + ("word " * 200)})
            items.append({"role": "assistant", "content": "done " * 100})
        items.append({"role": "user", "content": "the current request"})
        fl.write_transcript(fl.transcript_path(self.d), items)
        a = self.agent(500, None)
        self.assertIs(a.compact_context(), False)
        self.assertEqual(a.orig_calls, 0)
        self.assertIn("compaction was deferred", a.log[0][1])

    def test_compaction_settings_error_fails_open(self):
        class Bad(FakeCompaction):
            @staticmethod
            def settings(cfg):
                raise ValueError("new shape")

        Fresh = fresh_agent_cls()
        self.assertTrue(cb._wrap_compact_context(SimpleNamespace(Agent=Fresh), Bad))
        a = self.agent(500, lambda t, l: "[harness] nope", cls=Fresh)
        self.assertEqual(a.compact_context(), "compacted")
        self.assertEqual(a.orig_calls, 1)


class TestStatic(unittest.TestCase):
    def test_integration_static_shape(self):
        d = cb.integration_static()
        for k in ("mode", "freehand", "patched", "runtime"):
            self.assertIn(k, d)
        self.assertIn(d["mode"], ("runtime", "patched-file", "mixed", "none"))


class TestRealFreeHand(unittest.TestCase):
    """Runs only where the real freehand package is importable (the FreeHand tool python)."""

    def setUp(self):
        try:
            import freehand  # noqa: F401
        except Exception:
            self.skipTest("freehand not importable in this interpreter")
        self._saved = dict(cb._state)
        self.addCleanup(lambda: cb._state.update(self._saved))

    def test_registry_installs_wrappers_and_selftest_passes(self):
        import freehand.addons as addons
        import freehand.hooks as hooks_mod
        import freehand.session as session_mod
        from freehand.runtime import agent as agent_mod
        reg = addons.registry()
        self.assertNotIn("context-fold", {k: v for k, v in (reg.errors or {}).items() if k == "context-fold"})
        self.assertTrue(cb._ours(session_mod.refresh_capabilities))
        self.assertTrue(cb._ours(hooks_mod.attach))
        self.assertTrue(cb._ours(agent_mod.Agent.compact_context))
        self.assertIn(cb.integration_static()["mode"], ("runtime", "patched-file"))
        res = cb.selftest()
        self.assertTrue(res["ok"], cb.selftest_text(res))

    def test_end_to_end_resume_note_and_compaction_deferral(self):
        import json
        import os
        import freehand.addons as addons
        import freehand.hooks as hooks_mod
        import freehand.session as session_mod
        from freehand.runtime import agent as agent_mod
        addons.registry()
        import shutil
        import uuid
        home = fl.freehand_home()            # a real session under the real home: the hook subprocess must find it
        d = home / "sessions" / ("test-corebridge-" + uuid.uuid4().hex[:12])
        d.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, d, True)
        if True:
            items = []
            for n in range(6):
                items.append({"role": "user", "content": f"request {n}: " + ("word " * 200)})
                items.append({"role": "assistant", "content": "done " * 100})
            items.append({"role": "user", "content": "current request"})
            fl.write_transcript(fl.transcript_path(d), items)
            prompt = "<prompt>x</prompt>" + chr(10) * 2 + "<capabilities>" + chr(10) + "- CLI old: gone" + chr(10) + "</capabilities>" + chr(10)
            (d / "prompt.md").write_text(prompt, encoding="utf-8", newline="")
            before_prompt = (d / "prompt.md").read_bytes()

            a = agent_mod.Agent(d)
            a.log_to_stderr = False
            a.items = list(items)            # what agent.start() loads on a resume
            a.cfg = {**agent_mod.DEFAULT_CONFIG, "provider": "stub", "model": "stub",
                     "compaction": {"enabled": True, "threshold_tokens": 10}}
            a.provider = SimpleNamespace(name="stub",
                                         add_note=lambda ag, text: ag.items.append({"role": "user", "content": text}))
            hooks_mod.attach(a, d, d)
            self.assertIsNotNone(getattr(a, "before_compaction_hook", None))
            self.assertIs(cb._agent_for(d), a)
            self.assertEqual(len(a.items), len(items))

            self.assertIs(session_mod.refresh_capabilities(d, d, project=False), False)
            self.assertEqual((d / "prompt.md").read_bytes(), before_prompt, "prompt.md must stay frozen")
            self.assertIn("capabilities changed", a.items[-1]["content"])

            deferred = a.compact_context(force=False)
            self.assertIs(deferred, False, "the hook must have vetoed the compaction")
            self.assertIn("context compaction was deferred", a.items[-1]["content"])
            recs = [json.loads(l) for l in (d / "log" / "journal.jsonl").read_text(encoding="utf-8").splitlines()
                    if l.strip()]
            kinds = [r["kind"] for r in recs]
            self.assertIn("capabilities_note", kinds)
            self.assertIn("compaction_deferred", kinds)
            dec = [r for r in recs if r["kind"] == "compaction_deferred"][-1]
            self.assertEqual(dec["limit"], 10)
            self.assertGreater(dec["tokens"], 10)
            state = json.loads((d / "folds" / fl.STATE_NAME).read_text(encoding="utf-8"))
            self.assertEqual(state.get("compact_vetoes"), 1)
            saved = json.loads(fl.transcript_path(d).read_text(encoding="utf-8"))["items"]
            self.assertIn("context compaction was deferred", saved[-1]["content"])


if __name__ == "__main__":
    unittest.main()
