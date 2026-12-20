"""Context Fold — FreeHand add-on entry.

Registers one capability line (so the model knows the command exists from its first turn) and the
`freehand fold ...` command, and installs the runtime bridge (corebridge.py: session/hook/agent wrappers, no
site-packages edits). The working parts are foldlib.py (pure logic), fold.py (the fh-fold CLI the model calls
through bash), hook.py (the hook events) and corebridge.py (the in-process integration).
"""
from __future__ import annotations

import sys
from pathlib import Path

CAPABILITY = (
    "- CLI fh-fold: context folding for long sessions. `fh-fold status` shows the foldable raw span, the fold "
    "blocks and the budget; `fh-fold apply` (digest on stdin or --digest-file) folds everything before the current "
    "request into one digest block and archives the folded text under the session's folds/ folder; `fh-fold merge` "
    "combines blocks; `fh-fold show B0001` prints a folded block, `fh-fold find TERM` searches every archive and "
    "digest (use it, or grep/sed on the folds/ folder, whenever a detail was folded away), and `fh-fold verify` "
    "checks the stack's digests, archives and raw copies; `fh-fold restore B0001` or `fh-fold undo` put a folded "
    "block's raw items back; `fh-fold selftest` checks the runtime integration. When a [fold] notice appears in the "
    "transcript, follow it."
)


def _fold_panel(data) -> object:
    """The Fold panel under the composer: folds, the last fold's cache hit / miss / recovery, context remaining."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import foldweb
    return foldweb.panel(str(data.get("session") or ""))


def _install_bridge() -> None:
    """Install the in-process runtime wrappers (corebridge.py): a tail note instead of a prompt.md rewrite on
    resume, the before_compaction hook, and compaction deferred to Fold. Stock FreeHand needs no file edits."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        import corebridge
        corebridge.install()
    except Exception:  # noqa: BLE001 - the add-on still works through its hooks and CLI without the bridge
        pass


def register(api) -> None:
    _install_bridge()
    api.capability_line(lambda: CAPABILITY)
    api.workbench_action("fold", _fold_panel)

    def cli(argv: list[str]) -> int:
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        import fold
        return fold.main(argv)

    api.cli("fold", "Context Fold: status, apply, merge, enable, disable", cli)
