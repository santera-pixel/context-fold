#!/usr/bin/env python3
"""fh-fold — the Context Fold command line the model runs through bash (also `freehand fold`).

    fh-fold status                         the foldable span, the block stack, the budget
    fh-fold apply <<'FOLDDIGEST'           fold every raw item before the current request into one digest block
    ...digest...
    FOLDDIGEST
    fh-fold apply --digest-file PATH       same, digest from a file
    fh-fold merge B0001-B0003 <<'...'      tier 2: adjacent blocks into one block that digests them
    fh-fold show B0001                     print a block's digest
    fh-fold find PATTERN                   search every archive (line numbers) and every block digest
    fh-fold verify [BLOCK]                 check archives, raw copies, restorability and state entries
    fh-fold restore B0001 [--dry-run]      put a fold block's raw items back in place of the block
    fh-fold undo [--dry-run]               restore the block produced by the most recent fold or merge
    fh-fold selftest                       check the integration with this FreeHand (wrappers, hooks, fh-fold)
    fh-fold disable | enable               mute / unmute Context Fold for this session
    fh-fold config                         effective settings and file locations
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import foldlib as fl  # noqa: E402


def _read_digest(args: argparse.Namespace) -> str:
    if getattr(args, "digest_file", None):
        if args.digest_file == "-":
            data = sys.stdin.buffer.read()
        else:
            try:
                data = Path(args.digest_file).read_bytes()
            except OSError as exc:
                raise fl.FoldError(f"cannot read digest file {args.digest_file}: {exc}") from None
    elif getattr(args, "digest", None) is not None:
        data = str(args.digest).encode("utf-8")
    else:
        try:
            data = sys.stdin.buffer.read()
        except OSError:
            data = b""
    return data.decode("utf-8", "replace").replace("\r\n", "\n").strip("\n")


def _add_digest_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--digest", help="the digest text itself (prefer stdin or --digest-file)")
    p.add_argument("--digest-file", help="read the digest from this file ('-' = stdin)")
    p.add_argument("--dry-run", action="store_true", help="show what would happen; write nothing")
    p.add_argument("--force", action="store_true", help="accept a short digest / a tiny span")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="fh-fold", description="Context Fold: cache-preserving context folding for FreeHand sessions.")
    ap.add_argument("--session", help="session directory (default: $FREEHAND_SESSION)")
    sub = ap.add_subparsers(dest="cmd", metavar="command")

    p = sub.add_parser("status", help="the foldable span, the block stack and the budget")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("apply", help="fold the raw span before the current request into one digest block")
    _add_digest_args(p)

    p = sub.add_parser("merge", help="merge adjacent fold blocks into one block (digest of digests)")
    p.add_argument("blocks", nargs="+", help="block ids, e.g. B0001 B0002 or B0001-B0003")
    _add_digest_args(p)

    p = sub.add_parser("show", help="print a block's digest")
    p.add_argument("block")

    p = sub.add_parser("find", help="search fold archives and block digests")
    p.add_argument("pattern")
    p.add_argument("--regex", action="store_true", help="treat the pattern as a regular expression")
    p.add_argument("--case-sensitive", action="store_true", help="match case (default: ignore case)")
    p.add_argument("--limit", type=int, default=40, help="stop after N hits (default 40)")
    p.add_argument("--context", type=int, default=0, help="show N lines around each archive hit")
    p.add_argument("--json", action="store_true", help="machine-readable result")

    p = sub.add_parser("verify", help="check the block stack: digests, archives, raw copies, restorability, state")
    p.add_argument("block", nargs="?")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("restore", help="put a fold block's raw items back in place of the block (undo one fold)")
    p.add_argument("block")
    p.add_argument("--dry-run", action="store_true", help="show what would happen; write nothing")

    p = sub.add_parser("undo", help="restore the block produced by the most recent fold or merge")
    p.add_argument("--dry-run", action="store_true", help="show what would happen; write nothing")

    p = sub.add_parser("selftest", help="check the runtime integration, hooks and fh-fold on this install")
    p.add_argument("--json", action="store_true", help="machine-readable report")
    sub.add_parser("enable", help="unmute Context Fold for this session")
    sub.add_parser("disable", help="mute Context Fold for this session (no [fold] notices)")
    sub.add_parser("config", help="effective settings and file locations")
    return ap


def run(args: argparse.Namespace) -> int:
    if args.cmd == "selftest":
        import corebridge
        res = corebridge.selftest()
        print(json.dumps(res, indent=1, ensure_ascii=False, default=str) if args.json else corebridge.selftest_text(res))
        return 0 if res.get("ok") else 1
    session = fl.resolve_session(args.session)
    if args.cmd == "status":
        if args.json:
            print(json.dumps(fl.status_data(session), indent=1, ensure_ascii=False))
        else:
            print(fl.status_text(session))
        return 0
    if args.cmd == "apply":
        res = fl.apply_fold(session, digest=_read_digest(args), dry_run=args.dry_run, force=args.force)
        print(res.receipt)
        return 0
    if args.cmd == "merge":
        ids = fl.parse_block_spec(args.blocks)
        res = fl.merge_blocks(session, ids, digest=_read_digest(args), dry_run=args.dry_run, force=args.force)
        print(res.receipt)
        return 0
    if args.cmd == "show":
        _, items = fl.load_transcript(fl.transcript_path(session))
        for it in items:
            if fl.is_block(it) and fl.block_id(it) == args.block.upper():
                print(fl.item_text(it))
                return 0
        print(f"fh-fold: no block {args.block} in this transcript")
        return 1
    if args.cmd == "find":
        res = fl.find_in_session(session, args.pattern, regex=args.regex,
                                 ignore_case=not args.case_sensitive, limit=args.limit, context=args.context)
        print(json.dumps(res, indent=1, ensure_ascii=False) if args.json else fl.find_text(res))
        return 0
    if args.cmd == "verify":
        res = fl.verify_session(session, block=args.block)
        print(json.dumps(res, indent=1, ensure_ascii=False) if args.json else fl.verify_text(res))
        return 0 if res.get("ok") else 1
    if args.cmd == "restore":
        print(fl.restore_block(session, args.block, dry_run=args.dry_run).receipt)
        return 0
    if args.cmd == "undo":
        print(fl.undo_last(session, dry_run=args.dry_run).receipt)
        return 0
    if args.cmd in ("enable", "disable"):
        fl.set_disabled(session, args.cmd == "disable")
        print(f"context-fold {'muted' if args.cmd == 'disable' else 'active'} for session {session.name}")
        return 0
    if args.cmd == "config":
        cfg = fl.load_config(session)
        print(json.dumps({"session": session.as_posix(), "config": cfg,
                          "files": [str(p) for p in fl._config_paths(session)],
                          "addon": fl.addon_root().as_posix()}, indent=1, ensure_ascii=False))
        return 0
    build_parser().print_help()
    return 2


def _normalize(argv: list[str]) -> list[str]:
    """Let --session come after the subcommand as well (argparse only takes it before), and map `help` to -h."""
    pre: list[str] = []
    rest: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--session" and i + 1 < len(argv):
            pre += ["--session", argv[i + 1]]
            i += 2
            continue
        if a.startswith("--session="):
            pre.append(a)
            i += 1
            continue
        rest.append(a)
        i += 1
    if rest and rest[0] == "help":
        rest = ["-h"] + rest[1:]
    return pre + rest


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(_normalize(list(sys.argv[1:] if argv is None else argv)))
    if not args.cmd:
        build_parser().print_help()
        return 2
    try:
        return run(args)
    except fl.FoldError as exc:
        print(f"fh-fold: {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001 - a broken fold must not look like a successful one
        print(f"fh-fold: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
