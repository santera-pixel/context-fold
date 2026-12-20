# Context Fold — FreeHand add-on

**Long FreeHand sessions without compaction: keep the prompt cache, keep the context small, keep everything that happened.**

[![tests](https://github.com/santera-pixel/context-fold/actions/workflows/ci.yml/badge.svg)](https://github.com/santera-pixel/context-fold/actions/workflows/ci.yml)

![The Fold popover in the FreeHand web app](docs/images/fold-panel.png)

## What it is

Every time the model is called, FreeHand resends the whole conversation. The provider caches that prefix so only the new tail is read at full price — until the context fills up and FreeHand's compaction rewrites the conversation from the top. The cache is lost (everything is re-read at full price) and the summary throws details away.

Context Fold does it differently. Finished turns are collapsed **in place** into a short digest, so the start of the conversation is never rewritten and the cache keeps hitting. Every folded turn is archived, line numbered, on disk — so nothing is really lost; `grep` still finds it. And because the cache survives, the session stays cheap for hours.

```
before   [ system ][ turn 1 ][ turn 2 ][ turn 3 ][ turn 4 … ][ turn 8 ][ request 9 ][ current exchange ]
after    [ system ][ B0001 digest ][ B0002 digest ][ request 9 ][ current exchange ]
```

In one real 8-hour session (1,104 model calls): the last request carried **32K tokens instead of ~2,088K**, and the whole session cost **$0.76 instead of ~$1.79** (at the same cached rates). No call would have fit a 256K window without folding — 694 of 1,104 would have overflowed it.

## Features

- **Folds instead of compacting** — finished turns become one short `[fold block B0001]` digest, written in place at the end of the span. The prompt head never changes, so the cache keeps hitting.
- **Nothing is lost** — every folded item is archived line numbered in `folds/B0001.md`; the model can `grep` and `sed` it like any file.
- **A fold index under every digest** — written by the tool, not the model: your exact requests, commands run, paths touched and errors seen, so a rushed digest cannot drop them.
- **Automatic** — hooks notice when the context is due, refuse the next command with the exact fold command to run, and nudge the model after a turn that never touched bash. No button to press.
- **Replaces compaction** — when FreeHand wants to compact, Context Fold is asked first and offers a fold instead. After 3 declined compactions, or on overflow, compaction still runs as a last resort.
- **A Fold panel in the app** — a chip under the composer: context left, cache hit, tokens saved, the last folds, alarms, and a hit-per-call chart.
- **Merge** — when the digest stack itself grows too big, old digests merge into one digest of digests.
- **Restore and undo** — `fh-fold restore B0001` puts the original turns back byte for byte; `fh-fold undo` reverses the last fold or merge.
- **Checkable** — `fh-fold verify` checks every archive, index and fact; `fh-fold find` searches archives; `fh-fold selftest` checks the runtime bridge.
- **Zero dependencies** — Python standard library only, no FreeHand file edits. Install, update and remove with the normal `freehand addons` commands.

## Screenshots

| `fh-fold status` — folds, stack, saved tokens, cache per call | `fh-fold verify` — every block, archive and index checked |
|---|---|
| ![fh-fold status](docs/images/cli-status.png) | ![fh-fold verify](docs/images/cli-verify.png) |

`fh-fold selftest` (runtime bridge check):

![fh-fold selftest](docs/images/cli-selftest.png)


## With and without Context Fold

Live session `20261220-143119-6ce192` (8.17 h, 1,104 calls, 33 folds, 4 merges, `deepseek/deepseek-v4.1-flash-1214` at `@preset/deep-cheap`). The *without* column is a counterfactual rebuilt from the session journal: every call's input plus the tokens of everything folded before it.

| metric | with Context Fold (measured) | without (counterfactual) |
|---|---:|---:|
| input tokens, last call | 32,542 | 2,087,963 |
| mean input tokens per call | 71,321 | 791,607 |
| calls over a 256K-token window | 0 | 694 of 1,104 |
| cache hit, mean / last call | 90.6% / 93.6% | not modelled |
| cost of the 1,104 calls | $0.7609 | $1.7882 cached estimate · $30.0854 uncached bound |

![Context size per call, with and without the fold](docs/images/context-with-vs-without.png)

![Cumulative cost, with and without the fold](docs/images/cost-with-vs-without.png)

![Cache hit rate per call; amber marks follow folds](docs/images/cache-hit-per-call.png)

![Where the tokens went: folded raw, digest written, last call with and without fold, compaction estimate](docs/images/savings.png)

Method, caveats and the raw sheets: **[docs/BENCHMARKS.md](docs/BENCHMARKS.md)**. The data is in [`docs/data/`](docs/data/) — `model-calls.csv`, `folds.csv`, `summary.csv` and the CLI transcripts.

## Install

```
freehand addons install https://github.com/santera-pixel/context-fold
freehand addons doctor context-fold
fh-fold selftest
```

Update with `freehand addons update context-fold`, remove with `freehand addons remove context-fold` (your archives stay). No pip, no build step, no FreeHand edits. Details in [docs/TECHNICAL.md](docs/TECHNICAL.md#install).

## Learn more

| Document | What it covers |
|---|---|
| [docs/TECHNICAL.md](docs/TECHNICAL.md) | how it wires into FreeHand, hooks, fold format, CLI reference, settings, safety, file map |
| [docs/BENCHMARKS.md](docs/BENCHMARKS.md) | with/without method, headline numbers, caveats, how to reproduce |
| [docs/DESIGN.md](docs/DESIGN.md) | why the fold is shaped this way |
| [docs/VERIFICATION.md](docs/VERIFICATION.md) | the measurements and live checks behind every claim |
| [CHANGELOG.md](CHANGELOG.md) | release notes (current: 1.0.3) |

Repository: <https://github.com/santera-pixel/context-fold> · License: MIT
