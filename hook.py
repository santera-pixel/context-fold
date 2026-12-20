#!/usr/bin/env python3
"""Context Fold hooks. Three events, one job: make the model fold when the raw span is over budget.

    pre_bash          blocking: a bash command other than fh-fold is refused with the fold directive as its result
    post_turn         appends a [fold] notice at the end of the turn (the model reads it before its next request)
    on_session_start  the same notice when a session is opened/resumed with a fold already due

The harness passes a JSON event on stdin: {"event", "session", "cwd", ...}; post_turn adds "status"/"elapsed_s",
pre_bash adds "command". The notice is written straight into <session>/transcript.json, the harness's own channel for
transcript edits (journal: transcript_edit); the harness adopts it and keeps anything appended after it. The pre_bash
gate never edits anything: a non-zero exit with the directive on stderr is the harness's refusal protocol.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import foldlib as fl  # noqa: E402


def _payload() -> dict:
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace").strip()
        data = json.loads(raw) if raw else {}
    except (OSError, ValueError):
        data = {}
    return data if isinstance(data, dict) else {}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    payload = _payload()
    event = argv[0] if argv else str(payload.get("event") or "post_turn")
    name = str(payload.get("session") or "")
    if not name:
        return 0
    session_dir = fl.freehand_home() / "sessions" / name
    if not session_dir.is_dir():
        return 0
    if event == "before_compaction":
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
