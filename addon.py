"""Context Fold — FreeHand add-on entry.

Registers one capability line (so the model knows the command exists from its first turn) and the
`freehand fold ...` command. The working parts are foldlib.py (pure logic), fold.py (the fh-fold CLI the model calls
through bash) and hook.py (the post_turn / on_session_start notice).
"""
from __future__ import annotations

import sys
from pathlib import Path

CAPABILITY = (
    "- CLI fh-fold: context folding for long sessions. `fh-fold status` shows the foldable raw span, the fold "
    "blocks and the budget; `fh-fold apply` (digest on stdin or --digest-file) folds everything before the current "
    "request into one digest block and archives the folded text under the session's folds/ folder; `fh-fold merge` "
    "combines blocks. When a [fold] notice appears in the transcript, follow it."
)


def _fold_panel(data) -> object:
    """The Fold panel under the composer: folds, the last fold's cache hit / miss / recovery, context remaining."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import foldweb
    return foldweb.panel(str(data.get("session") or ""))


def register(api) -> None:
    api.capability_line(lambda: CAPABILITY)
    api.workbench_action("fold", _fold_panel)

    def cli(argv: list[str]) -> int:
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        import fold
        return fold.main(argv)

    api.cli("fold", "Context Fold: status, apply, merge, enable, disable", cli)
