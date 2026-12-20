#!/usr/bin/env python3
"""Context Fold hooks. Three events, one job: make the model fold when the raw span is over budget.

    pre_bash          blocking: a bash command other than fh-fold is refused with the fold directive as its result
    post_turn         appends a [fold] notice at the end of the turn (the model reads it before its next request)
    on_session_start  the same notice when a session is opened/resumed with a fold already due
    before_compaction the upstream event: vetoes a compaction with the fold directive when Fold can take over

The harness passes a JSON event on stdin: {"event", "session", "cwd", ...}; post_turn adds "status"/"elapsed_s",
pre_bash adds "command". The notice is written straight into <session>/transcript.json, the harness's own channel for
transcript edits (journal: transcript_edit); the harness adopts it and keeps anything appended after it. The pre_bash
gate never edits anything: a non-zero exit with the directive on stderr is the harness's refusal protocol.

Fail-open: a broken foldlib (import error) or a missing fh-fold command exits 0, so a gate can never lock the model
out of its tools the way an uncaught import error would. FH_FOLD_GATE=0 is the runtime kill switch (see foldlib).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import foldlib as fl  # noqa: E402
except Exception:  # noqa: BLE001 - a broken foldlib must never lock the model out of its tools
    fl = None  # type: ignore[assignment]


def _payload() -> dict:
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace").strip()
        data = json.loads(raw) if raw else {}
    except (OSError, ValueError):
        data = {}
    return data if isinstance(data, dict) else {}


def _fh_fold_available() -> bool:
    """True when the model has a working fh-fold to run: on PATH, via FH_FOLD_BIN, or the standard shim path."""
    env = os.environ.get("FH_FOLD_BIN")
    if env:
        return Path(env).exists()
    if shutil.which("fh-fold"):
        return True
    bin_dir = None
    try:
        bin_dir = fl.freehand_home() / "bin"
    except Exception:  # noqa: BLE001
        bin_dir = Path.home() / ".freehand" / "bin"
    return any((bin_dir / n).exists() for n in ("fh-fold", "fh-fold.cmd", "fh-fold.exe", "fh-fold.ps1"))


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    payload = _payload()
    event = argv[0] if argv else str(payload.get("event") or "post_turn")
    name = str(payload.get("session") or "")
    if not name or fl is None:
        return 0
    try:
        session_dir = fl.freehand_home() / "sessions" / name
    except Exception:  # noqa: BLE001
        return 0
    if not session_dir.is_dir():
        return 0
    if event == "before_compaction":
        if not _fh_fold_available():
            return 0                      # nothing for the model to run: let the harness compact
        try:
            note = fl.compaction_decision(session_dir)
        except Exception:  # noqa: BLE001 - never break compaction over a broken fold
            return 0
        if note:
            try:
                sys.stderr.write(note)
                sys.stderr.flush()
            except OSError:
                pass
            return 3
        return 0
    if event == "pre_bash":
        if not _fh_fold_available():
            return 0                      # a directive the model cannot run must not block its command
        try:
            reason = fl.gate_decision(session_dir, str(payload.get("command") or ""))
        except Exception:  # noqa: BLE001 - a broken gate must not block every command
            return 0
        if reason:
            try:
                sys.stderr.write(reason)
                sys.stderr.flush()
            except OSError:
                pass
            return 3
        return 0
    try:
        text = fl.maybe_nudge(session_dir, event=event)
    except Exception:  # noqa: BLE001 - the hook is observational: never fail a turn over it
        return 0
    if text:
        try:
            sys.stderr.write(f"context-fold: [fold] notice added ({len(text)} chars)\n")
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
