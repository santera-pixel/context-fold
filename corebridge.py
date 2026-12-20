"""corebridge — Context Fold's runtime integration, installed in-process; no site-packages file is edited.

FreeHand 0.1.5 (stock) has no before_compaction hook and rewrites a resumed session's prompt.md whenever the
capability list changed — a rewrite of the prompt head breaks the provider's prompt cache from the first token.
FreeHand loads every enabled add-on's addon.py in its own process when it first builds the capability list
(freehand.addons.Registry._load), so addon.py calls install() at that moment and the wrappers below replace three
objects on the already-imported modules:

    session.refresh_capabilities(d, cwd, project)   capability changes become a tail note; prompt.md stays frozen
    hooks.attach(agent, session_dir, cwd)           also wires agent.before_compaction_hook (run_event blocking)
    Agent.compact_context(self, *, force=False)     a vetoing before_compaction hook defers compaction to Fold:
                                                    note appended, transcript saved, `compaction_deferred` journaled;
                                                    force=True (overflow) and a silent hook compact as before

Every wrapper checks the stock signature it replaces and fails open (delegates to the original) if FreeHand changes
shape. `fh-fold selftest` exercises all three live against the installed FreeHand; `integration_static()` reports
which integration the installed files allow without importing them (used by `fh-fold status`).
"""
from __future__ import annotations

import importlib
import importlib.util
import inspect
import re
import sys
import time
import weakref
from pathlib import Path
from typing import Any

MARK = "_context_fold_wrapper"
DEFERRED_PREFIX = "[harness] context compaction was deferred"

_state: dict[str, Any] = {"installed": False, "wrappers": {}, "errors": [], "freehand": ""}
_agents: "weakref.WeakValueDictionary[str, Any]" = weakref.WeakValueDictionary()


def _mark(fn, name: str):
    try:
        setattr(fn, MARK, name)
    except (AttributeError, TypeError):
        pass
    return fn


def _ours(fn) -> bool:
    return bool(getattr(fn, MARK, None))


def _key(session_dir) -> str:
    try:
        return str(Path(session_dir).resolve()).lower() if sys.platform == "win32" else str(Path(session_dir).resolve())
    except OSError:
        return str(session_dir)


def _remember(agent, session_dir) -> None:
    try:
        _agents[_key(session_dir)] = agent
    except TypeError:            # the agent object is not weak-referenceable: nothing to remember
        pass


def _agent_for(session_dir):
    try:
        return _agents.get(_key(session_dir))
    except Exception:  # noqa: BLE001
        return None


def _home() -> Path:
    try:
        auth = importlib.import_module("freehand.runtime.auth")
        return Path(auth.home())
    except Exception:  # noqa: BLE001
        return Path.home() / ".freehand"


# ---- 1. session.refresh_capabilities: a tail note, never a prompt.md rewrite ------------------------------------ #

def capability_note(d: Path, cwd: Path, project: bool, session_mod) -> str | None:
    """What changed in this installation's capabilities since the session's prompt.md was written, as a note to
    append to the conversation. prompt.md is left untouched (it heads every request; rewriting it invalidates the
    provider's prompt cache from the first token). None when nothing the model needs told changed."""
    p = Path(d) / "prompt.md"
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    fresh = session_mod.capabilities(Path(cwd), project).strip()
    start, end = text.find("<capabilities>"), text.find("</capabilities>")
    old = text[start:end + len("</capabilities>")] if start >= 0 and end > start else ""
    if not old:
        if not fresh:
            return None
        return ("[harness] this session's system prompt was written before capabilities existed. What this "
                "installation has beyond bash, as of now:\n" + fresh)
    if fresh == old:
        return None
    old_lines = [l.strip() for l in old.splitlines() if l.strip().startswith("- ")]
    new_lines = [l.strip() for l in fresh.splitlines() if l.strip().startswith("- ")]
    added = [l for l in new_lines if l not in old_lines]
    removed = [l for l in old_lines if l not in new_lines]
    if not added and not removed:
        return None
    parts = ["[harness] capabilities changed since this session's system prompt was written; the prompt itself "
             "is kept frozen so the prompt cache stays valid."]
    if added:
        parts.append("Now available:\n" + "\n".join(added))
    if removed:
        parts.append("No longer listed:\n" + "\n".join(removed))
    parts.append("Full reference on disk: " + str(_home() / "CAPABILITIES.md") + ".")
    return "\n".join(parts)


def _note_transcript(d: Path, note: str) -> bool:
    """No live agent to tell (a caller outside the agent's own resume path): append the note to transcript.json as a
    user item, the same channel the fold notices use. The harness adopts appended items on its next save."""
    try:
        import foldlib as fl
        path = fl.transcript_path(d)
        _, items = fl.load_transcript(path)
        if not items:
            return False
        fl.write_transcript(path, list(items) + [{"role": "user", "content": note}])
        return True
    except Exception:  # noqa: BLE001
        return False


def _deliver_note(d: Path, note: str, agent: Any = None) -> bool:
    agent = agent if agent is not None else _agent_for(d)
    if agent is not None:
        try:
            agent.append_note(note)
            agent.save_transcript()
            agent.journal("capabilities_note", chars=len(note))
            return True
        except Exception:  # noqa: BLE001 - fall through to the transcript
            pass
    return _note_transcript(d, note)


def _wrap_refresh_capabilities(session_mod) -> bool:
    orig = getattr(session_mod, "refresh_capabilities", None)
    if orig is None:
        return False
    if _ours(orig):
        return True
    try:
        params = inspect.signature(orig).parameters
    except (TypeError, ValueError):
        return False
    if not all(k in params for k in ("d", "cwd", "project")):
        return False

    def refresh_capabilities(d, cwd, project=True):
        try:
            note = capability_note(Path(d), Path(cwd), project, session_mod)
        except Exception:  # noqa: BLE001 - a broken capability diff is not worth the prompt cache
            return False
        if note:
            _deliver_note(Path(d), note)
        return False                     # the prompt HEAD never changes: the caller does not reload prompt.md

    _mark(refresh_capabilities, "refresh_capabilities")
    session_mod.refresh_capabilities = refresh_capabilities
    return True


# ---- 2. hooks.attach: also wire agent.before_compaction_hook --------------------------------------------------- #

def _wrap_attach(hooks_mod) -> bool:
    orig = getattr(hooks_mod, "attach", None)
    run_event = getattr(hooks_mod, "run_event", None)
    if orig is None or run_event is None:
        return False
    if _ours(orig):
        return True
    try:
        params = inspect.signature(orig).parameters
    except (TypeError, ValueError):
        return False
    if not all(k in params for k in ("agent", "session_dir", "cwd")):
        return False

    def attach(agent, session_dir, cwd):
        out = orig(agent, session_dir, cwd)
        try:
            _remember(agent, session_dir)
            if getattr(agent, "before_compaction_hook", None) is None:
                sid = Path(session_dir).name
                cwd_p = Path(cwd)

                def before_compaction(tokens: int, limit: int) -> str | None:
                    return run_event("before_compaction",
                                     {"session": sid, "cwd": str(cwd_p), "tokens": tokens, "limit": limit},
                                     cwd=cwd_p, blocking=True)

                agent.before_compaction_hook = before_compaction
        except Exception:  # noqa: BLE001 - never break session start over the compaction hook
            pass
        return out

    _mark(attach, "hooks_attach")
    hooks_mod.attach = attach
    return True


# ---- 3. Agent.compact_context: defer to Fold, or compact as stock ---------------------------------------------- #

def _fold_note(session_dir: Path) -> str | None:
    """Direct fallback when no hook is wired on the agent (should not happen in the app): ask foldlib."""
    try:
        import foldlib as fl
        if not (session_dir / "transcript.json").is_file():
            return None
        return fl.compaction_decision(session_dir)
    except Exception:  # noqa: BLE001
        return None


def _hook_note(note: Any) -> str | None:
    """Accept a hook's veto text only when it is a real note, not a harness error string ("hook timed out", ...)."""
    if not isinstance(note, str) or not note.strip():
        return None
    if note.startswith(DEFERRED_PREFIX) or note.startswith("[harness]") or note.startswith("[fold]"):
        return note
    return None


def _wrap_compact_context(agent_mod, compaction_mod) -> bool:
    agent_cls = getattr(agent_mod, "Agent", None)
    orig = getattr(agent_cls, "compact_context", None) if agent_cls is not None else None
    if orig is None:
        return False
    if _ours(orig):
        return True
    try:
        params = inspect.signature(orig).parameters
    except (TypeError, ValueError):
        return False
    if "force" not in params or not all(hasattr(compaction_mod, n) for n in ("settings", "context_tokens", "threshold")):
        return False

    def compact_context(self, *, force: bool = False):
        if not force:
            try:
                opts = compaction_mod.settings(self.cfg)
                before = compaction_mod.context_tokens(self)
                limit = compaction_mod.threshold(
                    self.cfg, opts if opts["enabled"] else {**opts, "threshold_tokens": None})
                if limit is not None and before > limit:
                    hook = getattr(self, "before_compaction_hook", None)
                    if hook is not None:
                        try:
                            note = _hook_note(hook(before, limit))
                        except Exception:  # noqa: BLE001 - a broken hook must never stop compaction
                            note = None
                    else:
                        note = _fold_note(Path(self.h))
                    if note:
                        self.append_note(note)
                        self.save_transcript()
                        self.journal("compaction_deferred", tokens=before, limit=limit, note_chars=len(note))
                        return False
            except Exception:  # noqa: BLE001 - an unexpected shape fails open into the stock method
                pass
        return orig(self, force=force)

    _mark(compact_context, "compact_context")
    agent_cls.compact_context = compact_context
    return True


# ---- in-flight guard ------------------------------------------------------------------------------------------ #

def _guard_inflight_refresh() -> bool:
    """When install() runs from inside FreeHand's stock refresh_capabilities (the TUI path: the add-on is loaded by
    the capabilities() call that function is making), that call is already past our wrapper and will write
    prompt.md at its end. Capture its arguments and the agent from the stack and suppress that one write: the note
    is delivered as usual and the stock function still reports "changed" (the caller reloads the same prompt)."""
    try:
        f = sys._getframe(1)
    except ValueError:
        return False
    target = None
    agent = None
    frame = f
    while frame is not None:
        loc = frame.f_locals
        code = frame.f_code
        if target is None and code.co_name == "refresh_capabilities" and "d" in loc and "cwd" in loc:
            target = (Path(loc["d"]), Path(loc["cwd"]), bool(loc.get("project", True)))
        if agent is None and "agent" in loc and hasattr(loc["agent"], "append_note"):
            agent = loc["agent"]
        if agent is None and "self" in loc and hasattr(getattr(loc["self"], "agent", None), "append_note"):
            agent = loc["self"].agent
        frame = frame.f_back
    if target is None:
        return False
    d, cwd, project = target
    if agent is not None:                # attach() ran before the wrappers existed: wire the hook onto this agent
        try:
            _remember(agent, d)
            if getattr(agent, "before_compaction_hook", None) is None:
                hooks_mod = importlib.import_module("freehand.hooks")
                sid = d.name

                def before_compaction(tokens: int, limit: int, _sid=sid, _cwd=cwd, _run=hooks_mod.run_event):
                    return _run("before_compaction",
                                {"session": _sid, "cwd": str(_cwd), "tokens": tokens, "limit": limit},
                                cwd=_cwd, blocking=True)

                agent.before_compaction_hook = before_compaction
        except Exception:  # noqa: BLE001
            pass
    import pathlib
    if _ours(pathlib.Path.write_bytes):
        return False
    orig = pathlib.Path.write_bytes
    deadline = time.monotonic() + 3.0

    def write_bytes(self, data):
        try:
            if (time.monotonic() < deadline and self.name == "prompt.md"
                    and _key(self.parent) == _key(d)):
                try:
                    session_mod = importlib.import_module("freehand.session")
                    note = capability_note(d, cwd, project, session_mod)
                except Exception:  # noqa: BLE001
                    note = None
                if note:
                    _deliver_note(d, note, agent=agent)
                return len(data)         # suppressed: prompt.md keeps its bytes
        except Exception:  # noqa: BLE001
            pass
        return orig(self, data)

    _mark(write_bytes, "path_write_guard")
    pathlib.Path.write_bytes = write_bytes
    return True


# ---- install / state ------------------------------------------------------------------------------------------ #

def install() -> dict[str, Any]:
    """Install the three wrappers in this process. Idempotent, never raises."""
    if _state["installed"]:
        return state()
    errors: list[str] = []
    try:
        import freehand
        _state["freehand"] = str(getattr(freehand, "__version__", ""))
    except Exception as exc:  # noqa: BLE001 - not inside FreeHand: nothing to bridge
        _state["errors"] = [f"freehand not importable: {exc}"]
        return state()
    mods: dict[str, Any] = {}
    for label, name in (("session", "freehand.session"), ("hooks", "freehand.hooks"),
                        ("agent", "freehand.runtime.agent"), ("compaction", "freehand.runtime.compaction")):
        try:
            mods[label] = importlib.import_module(name)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"import {name}: {type(exc).__name__}: {exc}")
    wrappers = {"refresh_capabilities": False, "hooks_attach": False, "compact_context": False}
    try:
        if "session" in mods:
            wrappers["refresh_capabilities"] = _wrap_refresh_capabilities(mods["session"])
        if "hooks" in mods:
            wrappers["hooks_attach"] = _wrap_attach(mods["hooks"])
        if "agent" in mods and "compaction" in mods:
            wrappers["compact_context"] = _wrap_compact_context(mods["agent"], mods["compaction"])
    except Exception as exc:  # noqa: BLE001
        errors.append(f"install: {type(exc).__name__}: {exc}")
    _state["wrappers"] = wrappers
    _state["errors"] = errors
    _state["installed"] = bool(any(wrappers.values()))
    try:
        _guard_inflight_refresh()
    except Exception:  # noqa: BLE001
        pass
    return state()


def state() -> dict[str, Any]:
    """What this process has installed (live objects, not files)."""
    return {"installed": _state["installed"], "wrappers": dict(_state["wrappers"]),
            "errors": list(_state["errors"]), "freehand": _state["freehand"], "agents": len(_agents)}


def _has(path: Path, needle: str) -> bool:
    try:
        return needle in path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def integration_static() -> dict[str, Any]:
    """Which integration the installed FreeHand files can use — read from source, no import, no side effects."""
    try:
        spec = importlib.util.find_spec("freehand")
    except Exception:  # noqa: BLE001
        spec = None
    root = Path(spec.origin).parent if spec is not None and spec.origin else None
    here = Path(__file__).resolve().parent
    runtime = (here / "corebridge.py").is_file() and _has(here / "addon.py", "corebridge")
    if root is None or not root.is_dir():
        return {"mode": "none", "freehand": "", "patched": [], "runtime": False,
                "detail": "freehand package not found"}
    version = ""
    try:
        hit = re.search(r'__version__\s*=\s*["\']([^"\']+)', (root / "__init__.py").read_text(encoding="utf-8"))
        version = hit.group(1) if hit else ""
    except OSError:
        pass
    flags = {
        "capability_note": _has(root / "session.py", "def capability_update"),
        "compaction_hook": _has(root / "hooks.py", "before_compaction_hook"),
        "compaction_deferral": _has(root / "runtime" / "agent.py", "compaction_deferred"),
    }
    patched = [k for k, v in flags.items() if v]
    if len(patched) == len(flags):
        mode = "patched-file"
    elif len(patched) == 0 and runtime:
        mode = "runtime"
    elif runtime:
        mode = "mixed"
    else:
        mode = "none"
    return {"mode": mode, "freehand": version, "patched": patched, "runtime": bool(runtime)}


# ---- selftest ------------------------------------------------------------------------------------------------- #

def _check(checks: list, name: str, ok: bool, detail: str = "") -> bool:
    checks.append({"name": name, "ok": bool(ok), "detail": detail})
    return bool(ok)


def selftest() -> dict[str, Any]:
    """Load add-ons into this process, confirm the three wrappers are live, and exercise each one on throwaway
    data (a temp session for the capability note, a stub agent for the compaction deferral). Read-only on real
    sessions."""
    checks: list[dict[str, Any]] = []
    try:
        import freehand
        import freehand.addons as addons
        import freehand.hooks as hooks_mod
        import freehand.session as session_mod
        from freehand.runtime import agent as agent_mod
    except Exception as exc:  # noqa: BLE001
        _check(checks, "import freehand", False, f"{type(exc).__name__}: {exc}")
        return {"ok": False, "checks": checks}
    _check(checks, "import freehand", True, str(getattr(freehand, "__version__", "?")))

    reg = addons.registry()
    err = (reg.errors or {}).get("context-fold")
    _check(checks, "add-on loads without error", not err, str(err or ""))

    st = state()
    if not st["installed"]:
        st = install()
    for key, label in (("refresh_capabilities", "session.refresh_capabilities wrapped"),
                       ("hooks_attach", "hooks.attach wrapped"),
                       ("compact_context", "Agent.compact_context wrapped")):
        ok = bool(st["wrappers"].get(key))
        _check(checks, label, ok, "" if ok else ("; ".join(st["errors"]) or "wrapper not installed"))
    _check(checks, "refresh_capabilities is the wrapper", _ours(getattr(session_mod, "refresh_capabilities", None)))
    _check(checks, "hooks.attach is the wrapper", _ours(getattr(hooks_mod, "attach", None)))
    _check(checks, "Agent.compact_context is the wrapper", _ours(getattr(agent_mod.Agent, "compact_context", None)))

    integ = integration_static()
    _check(checks, "integration", integ["mode"] in ("runtime", "patched-file"),
           f"mode {integ['mode']} on FreeHand {integ['freehand']}")

    try:
        import json
        manifest = json.loads((Path(__file__).resolve().parent / "addon.json").read_text(encoding="utf-8"))
        declared = manifest.get("hooks") or {}
        missing = [e for e in ("pre_bash", "post_turn", "on_session_start", "before_compaction") if not declared.get(e)]
        _check(checks, "manifest hook events", not missing, "missing: " + ", ".join(missing) if missing else "")
    except Exception as exc:  # noqa: BLE001
        _check(checks, "manifest hook events", False, f"{type(exc).__name__}: {exc}")

    import shutil
    found = shutil.which("fh-fold")
    _check(checks, "fh-fold on PATH", bool(found), found or "not found — the bash gate would refuse every command")

    import tempfile
    try:
        import foldlib as fl
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "selftest-session"
            d.mkdir()
            prompt = ("<prompt>frozen head</prompt>\n\n<capabilities>\n"
                      "- CLI nonexistent: a capability this installation no longer has\n</capabilities>\n")
            (d / "prompt.md").write_text(prompt, encoding="utf-8", newline="")
            fl.write_transcript(fl.transcript_path(d), [{"role": "user", "content": "hello"}])
            before = (d / "prompt.md").read_bytes()
            changed = session_mod.refresh_capabilities(d, Path(td), project=False)
            after = (d / "prompt.md").read_bytes()
            _, items = fl.load_transcript(fl.transcript_path(d))
            note = items[-1].get("content") if len(items) > 1 else ""
            _check(checks, "resume keeps prompt.md frozen", after == before and changed is False,
                   "bytes changed" if after != before else ("reload requested" if changed else ""))
            _check(checks, "capability diff delivered as a tail note",
                   isinstance(note, str) and "capabilities changed" in note, str(note)[:80])
    except Exception as exc:  # noqa: BLE001
        _check(checks, "behaviour: capability tail note", False, f"{type(exc).__name__}: {exc}")

    try:
        class Stub:
            def __init__(self):
                self.cfg = {"provider": "stub", "model": "stub",
                            "compaction": {"enabled": True, "threshold_tokens": 10}}
                self.meta = {"turn": 1, "compaction_usage": {}}
                self.items = [{"role": "user", "content": "x" * 400}]
                self.provider = type("P", (), {"name": "stub"})()
                self.prompt = ""
                self.tools = []
                self.h = Path(tempfile.gettempdir()) / "selftest-no-session"
                self.log: list = []
                self.before_compaction_hook = lambda tokens, limit: f"{DEFERRED_PREFIX}: fold now (stub)"
            def append_note(self, text): self.log.append(("note", text))
            def save_transcript(self): self.log.append(("save",))
            def journal(self, kind, **fields): self.log.append(("journal", kind, fields))

        stub = Stub()
        defer = agent_mod.Agent.compact_context(stub, force=False)
        kinds = [e[0] for e in stub.log]
        jrnl = [e for e in stub.log if e[0] == "journal"]
        _check(checks, "compaction threshold defers to Fold",
               defer is False and "note" in kinds and "save" in kinds
               and any(e[1] == "compaction_deferred" for e in jrnl),
               f"returned {defer!r}, actions {kinds}")
    except Exception as exc:  # noqa: BLE001
        _check(checks, "behaviour: compaction deferral", False, f"{type(exc).__name__}: {exc}")

    return {"ok": all(c["ok"] for c in checks), "checks": checks, "integration": integ, "state": st}


def selftest_text(res: dict[str, Any] | None = None) -> str:
    res = res if res is not None else selftest()
    out = ["context-fold selftest · " + ("PASS" if res.get("ok") else "FAIL")]
    integ = res.get("integration") or {}
    if integ:
        out.append(f"integration: {integ.get('mode')} · FreeHand {integ.get('freehand') or '?'}"
                   + (f" · patched-file: {', '.join(integ.get('patched') or [])}" if integ.get("patched") else ""))
    for c in res.get("checks", []):
        tail = f" — {c['detail']}" if c["detail"] and not c["ok"] else ""
        out.append(("  ok   " if c["ok"] else "  FAIL ") + c["name"] + tail)
    return "\n".join(out)


if __name__ == "__main__":
    sys.exit(0 if selftest()["ok"] else 1)
