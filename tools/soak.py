#!/usr/bin/env python3
"""Randomized soak test for Context Fold (0.9.0).

A synthetic session is driven through random exchanges, folds, merges, restores and undos with a seeded RNG.
After every step the invariants are checked:

  * every marker ever written is still somewhere: transcript, folds/*.md or folds/*.json (nothing is lost);
  * fh-fold verify reports ok and no warnings; block_health is ok; status_data and the panel payload work;
  * a fold replaces exactly the foldable span and its raw copy holds exactly those items;
  * a merge replaces exactly the run of blocks it names;
  * restore and undo splice the raw items back byte-for-byte;
  * find_in_session finds markers that live only in an archive;
  * at the end every block is restored and every marker is back in the transcript.

Run from the add-on folder:
    python tools/soak.py                 # 60 cycles, seed 20261220
    python tools/soak.py --cycles 400 --seed 7 --verbose
Exit code 0 when clean, 1 on the first reported violations.
"""
from __future__ import annotations

import argparse
import copy
import json
import random
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import foldlib as fl  # noqa: E402
import foldweb  # noqa: E402

CFG = dict(fl.DEFAULTS, enabled=True, chars_per_token=4.0, budget_tokens=400, min_fold_tokens=30,
           digest_min_chars=40, merge_hint_tokens=1000000, context_window=0)
WORDS = ("alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau "
         "upsilon phi chi psi omega").split()
UNI = ["h\u00e9llo", "\u65e5\u672c\u8a9e", "emoji \U0001f642", "na\u00efve caf\u00e9", "\u2192 \u2713 \u2264"]


def parts_for(directory: Path, bid: str) -> list:
    """The transcript items a block expands back into (raw items for a fold, the digest blocks for a merge)."""
    data = fl._read_raw(directory, bid)
    return data.get("blocks") if data.get("kind") == "merge" else data.get("items")


class Soak:
    def __init__(self, rng: random.Random, directory: Path, verbose: bool = False):
        self.rng = rng
        self.dir = directory
        self.verbose = verbose
        self.seq = 0
        self.markers: list[str] = []
        self.archived: list[str] = []
        self.ops: dict[str, int] = {}
        self.failures: list[str] = []

    # ---- helpers ----------------------------------------------------------------------------------------------- #
    def fail(self, msg: str) -> None:
        self.failures.append(msg)
        print("FAIL: " + msg)

    def count(self, op: str) -> None:
        self.ops[op] = self.ops.get(op, 0) + 1
        if self.verbose and op not in ("append", "verify", "check"):
            print("  " + op)

    def marker(self) -> str:
        self.seq += 1
        m = "MK%05d" % self.seq
        self.markers.append(m)
        return m

    def body(self, marker: str, size: int) -> str:
        out = [marker]
        n = len(marker)
        while n < size:
            w = self.rng.choice(WORDS) + self.rng.choice(["", "", " ", " " + self.rng.choice(UNI)])
            out.append(w)
            n += len(w) + 1
        return " ".join(out)

    def items(self) -> list:
        return fl.load_transcript(fl.transcript_path(self.dir))[1]

    def blocks(self, items=None) -> list[str]:
        return [fl.block_id(it) for it in (self.items() if items is None else items) if fl.is_block(it)]

    # ---- session content --------------------------------------------------------------------------------------- #
    def exchange(self) -> list:
        rng = self.rng
        m = self.marker()
        tag = "t" + m.lower()
        body = self.body(m, rng.choice([30, 80, 200, 500, 1000]))
        out = [{"role": "user", "content": "request %s: %s" % (tag, body)}]
        for r in range(rng.choice([0, 1, 1, 2])):
            cid = "call_%s_%d" % (tag, r)
            mm = self.marker()
            cmd = "echo " + self.body(mm, rng.choice([20, 200, 600]))
            it = {"role": "assistant", "content": "working",
                  "tool_calls": [{"id": cid, "type": "function",
                                  "function": {"name": "bash", "arguments": json.dumps({"command": cmd})}}]}
            if rng.random() < 0.4:
                it["reasoning_content"] = "thinking about " + self.body(self.marker(), 80)
            out.append(it)
            out.append({"role": "tool", "tool_call_id": cid, "content": "output " + mm + ": " + self.body(mm, body.__len__() and rng.choice([50, 250, 700]))})
        out.append({"role": "user", "content": "[harness] turn %s | context %d / 256000 tokens"
                    % (m, rng.randint(8000, 90000))})
        out.append({"role": "assistant", "content": "done %s: %s" % (tag, self.body(self.marker(), rng.choice([30, 150, 400])))})
        return out

    def append(self) -> None:
        items = self.items()
        for _ in range(self.rng.choice([1, 1, 2, 3])):
            items = items + self.exchange()
        fl.write_transcript(fl.transcript_path(self.dir), items)
        self.count("append")

    # ---- invariants -------------------------------------------------------------------------------------------- #
    def haystack(self) -> str:
        parts = [fl.transcript_path(self.dir).read_text(encoding="utf-8")]
        for p in sorted(fl.folds_dir(self.dir).glob("*")):
            if p.suffix in (".md", ".json"):
                parts.append(p.read_text(encoding="utf-8", errors="replace"))
        return "\n".join(parts)

    def check_conserved(self, where: str) -> None:
        text = self.haystack()
        missing = [m for m in self.markers if m not in text]
        if missing:
            self.fail("%s: %d marker(s) lost, e.g. %s" % (where, len(missing), missing[:3]))

    def check_verify(self) -> None:
        res = fl.verify_session(self.dir, CFG)
        if not res["ok"]:
            self.fail("verify: problems %s" % (res["problems"][:3],))
        if res["warnings"]:
            self.fail("verify: warnings %s" % (res["warnings"][:3],))
        h = fl.block_health(self.dir)
        if not h["ok"]:
            self.fail("health: %s" % (h["problems"][:3],))
        st = fl.status_data(self.dir, CFG)
        for key in ("blocks", "foldable_tokens_est", "alarms", "health", "fold_due", "next_block", "can_undo"):
            if key not in st:
                self.fail("status: missing key %r" % (key,))
        panel = foldweb.panel("", directory=self.dir)
        if not panel.get("ok"):
            self.fail("panel: not ok (%s)" % (panel.get("reason"),))
        elif not isinstance(panel.get("history"), list) or len(panel["history"]) > foldweb.HISTORY_ROWS:
            self.fail("panel: bad history")
        if self.archived:
            m = self.rng.choice(self.archived)
            found = fl.find_in_session(self.dir, m, limit=5)
            if not found["hits"]:
                self.fail("find: archived marker %s not found" % m)
            self.count("find")
        self.count("verify")

    # ---- operations -------------------------------------------------------------------------------------------- #
    def digest(self, lead: str) -> str:
        words = " ".join(self.rng.choice(WORDS) for _ in range(self.rng.randint(12, 45)))
        return "%s: %s. Decisions: keep %s. Open: %s." % (lead, words, self.rng.choice(WORDS), self.rng.choice(UNI))

    def op_fold(self) -> bool:
        before = self.items()
        an = fl.analyze(before, CFG)
        if an.cut is None or an.foldable_tokens < CFG["min_fold_tokens"]:
            self.count("fold_skip")
            return False
        try:
            res = fl.apply_fold(self.dir, digest=self.digest("Soak digest"), cfg=CFG)
        except fl.FoldError as exc:
            self.fail("fold refused: %s" % exc)
            return False
        after = self.items()
        start = an.foldable[0]
        kept = [it for it in before[:an.cut] if fl.is_block(it)]
        expect = kept + ["<BLOCK>"] + before[an.cut:]
        at_cut = (len(after) == len(expect) and all(after[i] is not None and after[i] == kept[i] for i in range(len(kept)))
                  and len(after) > len(kept) and fl.is_block(after[len(kept)]) and fl.block_id(after[len(kept)]) == res.block_id)
        if not at_cut or after[:len(kept)] + ["<BLOCK>"] + after[len(kept) + 1:] != expect:
            self.fail("fold %s: transcript shape differs from the foldable span" % res.block_id)
        raw = fl._read_raw(self.dir, res.block_id)
        if raw.get("items") != [before[i] for i in an.foldable]:
            self.fail("fold %s: raw copy differs from the folded items" % res.block_id)
        archive = (fl.folds_dir(self.dir) / (res.block_id + ".md")).read_text(encoding="utf-8")
        for m in self.markers:
            if m in archive and m not in self.archived:
                self.archived.append(m)
        self.count("fold")
        return True

    def block_runs(self, items) -> list:
        runs, cur = [], []
        for it in items:
            if fl.is_block(it) and fl.raw_path(self.dir, fl.block_id(it)).exists():
                cur.append(fl.block_id(it))
            else:
                if len(cur) >= 2:
                    runs.append(cur)
                cur = []
        if len(cur) >= 2:
            runs.append(cur)
        return runs

    def op_merge(self) -> bool:
        before = self.items()
        runs = self.block_runs(before)
        if not runs:
            self.count("merge_skip")
            return False
        run = self.rng.choice(runs)
        ids = run[:self.rng.randint(2, len(run))]
        try:
            res = fl.merge_blocks(self.dir, ids, digest=self.digest("Merged digest"), cfg=CFG)
        except fl.FoldError as exc:
            self.fail("merge refused for adjacent %s: %s" % (ids, exc))
            return False
        after = self.items()
        i0 = next(i for i, it in enumerate(before) if fl.is_block(it) and fl.block_id(it) == ids[0])
        i1 = next(i for i, it in enumerate(before) if fl.is_block(it) and fl.block_id(it) == ids[-1])
        expect = before[:i0] + ["<MERGE>"] + before[i1 + 1:]
        got = ["<MERGE>" if fl.is_block(it) and fl.block_id(it) == res.block_id else it for it in after]
        if got != expect or not res.block_id.startswith("M"):
            self.fail("merge %s: transcript shape differs for %s" % (res.block_id, ids))
        raw = fl._read_raw(self.dir, res.block_id)
        if raw.get("ids") != ids or raw.get("blocks") != before[i0:i1 + 1]:
            self.fail("merge %s: raw copy differs from the merged blocks" % res.block_id)
        self.count("merge")
        return True

    def op_restore(self) -> bool:
        before = self.items()
        cands = [fl.block_id(it) for it in before if fl.is_block(it) and fl.raw_path(self.dir, fl.block_id(it)).exists()]
        if not cands:
            self.count("restore_skip")
            return False
        bid = self.rng.choice(cands)
        idx = next(i for i, it in enumerate(before) if fl.is_block(it) and fl.block_id(it) == bid)
        parts = parts_for(self.dir, bid)
        fl.restore_block(self.dir, bid)
        if self.items() != before[:idx] + parts + before[idx + 1:]:
            self.fail("restore %s: transcript differs from the raw splice" % bid)
        self.count("restore")
        return True

    def op_undo(self) -> bool:
        before = self.items()
        bid = fl.undo_candidate(self.dir, before)
        if bid is None:
            self.count("undo_skip")
            return False
        idx = next((i for i, it in enumerate(before) if fl.is_block(it) and fl.block_id(it) == bid), None)
        if idx is None:
            self.fail("undo: candidate %s is not in the transcript" % bid)
            return False
        parts = parts_for(self.dir, bid)
        try:
            fl.undo_last(self.dir)
        except fl.FoldError as exc:
            self.fail("undo %s refused: %s" % (bid, exc))
            return False
        if self.items() != before[:idx] + parts + before[idx + 1:]:
            self.fail("undo %s: transcript differs from the raw splice" % bid)
        self.count("undo")
        return True

    # ---- driver ------------------------------------------------------------------------------------------------ #
    def run(self, cycles: int) -> None:
        self.append()
        for n in range(1, cycles + 1):
            self.append()
            choices = [(self.op_fold, 5), (self.op_merge, 3), (self.op_restore, 4), (self.op_undo, 2)]
            pick = self.rng.uniform(0, sum(w for _, w in choices))
            for fn, w in choices:
                pick -= w
                if pick <= 0:
                    fn()
                    break
            if n % 5 == 0 or n == cycles:
                self.check_verify()
                self.check_conserved("cycle %d after verify" % n)
            if len(self.failures) > 20:
                print("too many failures, stopping at cycle %d" % n)
                return
        self.restore_all()

    def restore_all(self) -> None:
        guard = 0
        while guard < 5000:
            guard += 1
            blocks = [fl.block_id(it) for it in self.items()
                      if fl.is_block(it) and fl.raw_path(self.dir, fl.block_id(it)).exists()]
            if not blocks:
                break
            fl.restore_block(self.dir, blocks[-1])
            self.count("restore_all")
        left = self.blocks()
        if left:
            self.fail("restore_all: blocks left without raw copy: %s" % left)
        text = fl.transcript_path(self.dir).read_text(encoding="utf-8")
        missing = [m for m in self.markers if m not in text]
        if missing:
            self.fail("restore_all: %d marker(s) not back in the transcript, e.g. %s" % (len(missing), missing[:3]))
        self.check_conserved("restore_all")
        res = fl.verify_session(self.dir, CFG)
        if not res["ok"]:
            self.fail("restore_all: verify problems %s" % (res["problems"][:3],))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Randomized soak test for Context Fold.")
    ap.add_argument("--cycles", type=int, default=60)
    ap.add_argument("--seed", type=int, default=20261220)
    ap.add_argument("--keep", action="store_true", help="keep the synthetic session folder and print its path")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)
    tmp = tempfile.TemporaryDirectory(prefix="fh-fold-soak-")
    directory = Path(tmp.name)
    (directory / "transcript.json").write_text(json.dumps({"items": []}), encoding="utf-8")
    soak = Soak(random.Random(args.seed), directory, verbose=args.verbose)
    t0 = time.time()
    soak.run(args.cycles)
    dt = time.time() - t0
    ops = " ".join("%s=%d" % (k, soak.ops[k]) for k in sorted(soak.ops))
    text = fl.transcript_path(directory).read_text(encoding="utf-8")
    print("soak: seed=%d cycles=%d items=%d markers=%d archived=%d blocks_now=%d time=%.2fs"
          % (args.seed, args.cycles, len(soak.items()), len(soak.markers), len(soak.archived),
             len(soak.blocks()), dt))
    print("ops: " + ops)
    print("final markers in transcript: %d / %d" % (sum(1 for m in soak.markers if m in text), len(soak.markers)))
    if soak.failures:
        print("SOAK FAILED: %d violation(s)" % len(soak.failures))
        for f in soak.failures[:20]:
            print("  - " + f)
        code = 1
    else:
        print("SOAK OK")
        code = 0
    if args.keep:
        print("session kept at: " + str(directory))
    else:
        tmp.cleanup()
    return code


if __name__ == "__main__":
    sys.exit(main())
