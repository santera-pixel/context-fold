# Context Fold — FreeHand add-on

Cache-preserving context folding for long FreeHand sessions.

[![tests](https://github.com/santera-pixel/context-fold/actions/workflows/ci.yml/badge.svg)](https://github.com/santera-pixel/context-fold/actions/workflows/ci.yml)

Repository: <https://github.com/santera-pixel/context-fold> · Changes: [CHANGELOG.md](CHANGELOG.md) · License: MIT

A FreeHand transcript is only ever appended to (`keep + add`), which is what makes the provider's prompt cache pay
off: every request repeats the previous one word for word and only the new tail is read at full price. Compaction
throws that away — it rewrites the prompt from the top, so the whole context re-reads at full price and the summary
is lossy.

Context Fold keeps the cache and still bounds the context. When the finished turns before the current request get
over budget, the model collapses them into one digest block (`[fold block B0001] …`) and every folded item is
archived, line numbered, in `<session>/folds/B0001.md` — grep- and sed-able with the ordinary bash tool. Existing
blocks are never rewritten and the system prompt is never touched, so the head of the prompt stays byte-identical
and the cache keeps hitting. Only the new digest and the current exchange are read at full price.

```
before   [ system+tools ][ turn 1 ][ turn 2 ][ turn 3 ][ turn 4 … ][ turn 8 ][ request 9 ][ current exchange ]
after    [ system+tools ][ B0001 digest ][ B0002 digest ][ request 9 ][ current exchange ]
```

## What it wires into FreeHand

| Piece | Wired to |
|---|---|
| `pre_bash` hook | blocking gate: any bash command other than `fh-fold …` is refused, with the exact fold or merge directive as its result |
| `post_turn`, `on_session_start` hooks | append one `[fold] REQUIRED NOW …` notice (or a merge notice) at the end of the transcript |
| `fh-fold` binary | `status · apply · merge · show · enable · disable · config` |
| `freehand fold` | the same CLI registered as an add-on command |
| `before_compaction` hook | if a fold is due, vetoes FreeHand's compaction and hands the model the fold directive instead (after `compact_veto_max` vetoes compaction runs as a last resort) |
| runtime bridge (`corebridge.py`) | wraps `hooks.attach`, `Agent.compact_context` and `session.refresh_capabilities` in-process when the add-on loads: the compaction veto and the frozen prompt head work on stock FreeHand 0.1.5 with no file edits |
| `fold` workbench action + web assets | the Fold chip and popover on the shared rail under the composer (`foldweb.py`, `web/fold-panel.js`, `web/fold-panel.css`) |
| capability line | tells the model what `fh-fold` is and that `[fold]` notices must be followed |

The harness needs no patch for folding: hooks may edit `<session>/transcript.json` while a turn is in flight —
FreeHand adopts the edit (`load_transcript_if_edited`, journal `transcript_edit`) and keeps the in-flight turn's
items.

No FreeHand file is edited (0.5.0). FreeHand loads every enabled add-on's `addon.py` in its own process when it
first builds the capability list (`freehand.addons.Registry._load`), and the `freehand` CLI does that at start-up
(`addons.add_cli` in `main`), so `addon.py` calls `corebridge.install()` there. It wraps three stock 0.1.5 functions
on the already-imported modules; each wrapper checks the signature it replaces and fails open (delegates to the
original) if FreeHand changes shape:

- `hooks.attach` — also wires `agent.before_compaction_hook` (a blocking `run_event("before_compaction", …)`).
- `Agent.compact_context` — at the threshold (and not `force`) asks that hook; a note vetoes this compaction:
  `append_note`, `save_transcript`, journal `compaction_deferred`, return `False`. `force=True` (overflow) and a
  silent hook compact exactly as stock did.
- `session.refresh_capabilities` — `prompt.md` is the head of every request, so it is never rewritten: the
  added/removed capability lines become a `[harness]` tail note (journal `capabilities_note`) and the function
  returns `False` (the caller does not reload the prompt). When install runs from inside the stock function (a
  process that did not go through the CLI, e.g. importing `freehand.control` directly), a short-lived
  `Path.write_bytes` guard suppresses that one `prompt.md` write, delivers the note and wires the compaction hook
  onto the agent found on the call stack.

`fh-fold selftest` imports FreeHand in-process, loads the add-on, checks all three wrappers are live, checks the
manifest hooks and `fh-fold` on PATH, and runs each wrapper on throwaway data (a temp session for the capability
note, a stub agent for the deferred compaction). `fh-fold status` prints the integration mode read from files:
`runtime` (wrappers on stock FreeHand), `patched-file` (0.1.5 with the optional patch), `mixed` or `none`.

`patches/freehand-0.1.5-context-fold.patch` holds the same three changes as file edits, kept for reference and for
an upstream PR; installing it is optional and not needed for anything above.

## How a fold happens

The model acts on the **end** of the conversation. A suggestion buried mid-transcript was measured to be ignored
(see `docs/VERIFICATION.md`), so the directive always arrives either as the last message or as the tool result the
model reads right after a refused command:

1. The model calls bash. The `pre_bash` gate sees the foldable span over budget and refuses the command; the
   refusal text *is* the directive: the exact `fh-fold apply <<'FOLDDIGEST' … FOLDDIGEST` command to send next.
2. The model's next call is that command with a 300–900 word digest of the finished turns it chooses to write.
3. `fh-fold` writes `folds/B0001.md` (line-numbered archive of the folded items), replaces them in the transcript
   with `[fold block B0001]` + the digest + a deterministic **fold index** it writes itself (below), and prints a
   receipt with the new context size.
4. FreeHand adopts the edit and the model re-runs the command it was blocked on.

Turns that never touch bash are covered by the `post_turn` / `on_session_start` notice, which is appended as the
last transcript item so the model sees it before its next request.

When the digest stack itself grows past `merge_hint_tokens`, the gate asks for a tier-2 merge
(`fh-fold merge B0001-B0002` → `M0001`): a digest of digests. Merging rewrites the stack, so it costs one cache
re-read from the merge point; the thresholds keep that rare (about one merge per ten folds at defaults).

## The fold index — what the digest cannot lose

The digest is the model's own prose; the index underneath it is written by `fh-fold` from rules, so a vague or
rushed digest cannot take these away from the next turn:

- **user requests in the span, verbatim** (shortened to 180 chars, up to 12, then "… N more in the archive")
- tool call counts by name, and the **bash commands** it ran (first line, up to 90 chars, with repeats counted)
- **paths mentioned** in assistant text and tool results (Windows and POSIX paths; URLs excluded)
- **tool results reporting errors** (the last error-looking line of each, e.g. `ValueError: bad value`, up to 5)

It is appended inside the block, after the model's digest, under the line
`— fold index (written by fh-fold, not by the model) —`. A merge keeps the same idea: its index lists each merged
block's header (span, tokens, date, archive), so the provenance of an `M0001` stays readable. Every digest that
precedes a fold still defers to the archive for exact text: `grep -n` / `sed -n` on `folds/*.md`.

Set `auto_index: false` to turn it off; folds then carry only the model's digest, as before.

`fh-fold status` also reports the last fold's cache line (the fold call's hit vs its baseline, extra miss and cost,
and how many calls it took to recover) and the context window when the session config declares one — the same
telemetry the Fold panel draws.

## Replacing compaction

The runtime bridge provides the `before_compaction` event and the deferral on stock FreeHand (with the optional
patch the same logic lives in `runtime/agent.py`). When FreeHand is about to compact (its threshold is crossed and
`force` is false), the `before_compaction` hook is asked first. If Fold has something to fold, `compaction_decision()` returns the directive: the harness appends it
as a note, journals `compaction_deferred`, and lets the request run on the unchanged conversation. The model then
folds with `fh-fold apply` and the next request carries the shorter context. `compact_vetoes` is counted per
session, reset on every apply or merge, and after `compact_veto_max` (3) vetoes without a fold the veto stops and
FreeHand compacts — an overflow (`force=True`) always compacts. A muted or disabled session never vetoes.

Verified live (session `20261220-175458-69430a`, compaction threshold 3,000): `compaction_deferred` at turn 4
(5,330 tokens vs limit 3,000), the model folded 9 items into B0001, and the two later compactions that did run met
a transcript with nothing foldable left. Re-verified on stock FreeHand 0.1.5 with only the add-on installed
(`tests/test_corebridge.py::TestRealFreeHand`, and `fh-fold selftest`): a stub agent over threshold gets the note,
the saved transcript and the `compaction_deferred` journal entry, and `force=True` still compacts.

## The Fold panel

On the shared rail directly under the composer, on the left, a chip summarises the session: `Fold 3 · 77% ctx left`.
(The rail is one 30 px row: the Fold chip on the left, the OpenRouter and Command Code meter chips on the right.
Whichever add-on loads first creates `#fh-rail` right after the composer and the others join it; the rail keeps its
height when a chip hides, so the composer never moves. Session changes are followed through `freehand-session` and
`freehand-state`, so *New conversation* clears the chip.) Click it for the popover:

![The Fold popover open above the chip in the FreeHand web app](docs/images/fold-panel.png)

- **folds** (and the per-fold budget) · **merges** · gate refusals, in the header
- **last fold hit** — the cache hit of the request that first carried the new block (e.g. 33%, B0002, 142.0K
  tokens folded)
- **missed by fold** — tokens and dollars that request paid beyond its ordinary baseline (median of the 5 calls
  before the fold), and what the hit was before
- **hit back after** — calls and turns until the cache returned to its ordinary state
- **context window** — used / window / left, from `.state/meta.json` and the session config
- **cache** — warm / cool / cold state, hit rate, and calls since the last call
- **savings** — tokens folded, tokens the live stack holds, tokens saved and their share of folded, and the saving against a compaction estimate
- **history** — the last 8 folds and merges (newest first): block, tokens folded, hit, calls to recover, time
- **alarms** — the latest gate refusal, gate bypass, nudge or compaction defer, with counts by kind
- a health warning when a block's archive or merge raw copy is missing (`fh-fold verify` for details)
- a bar chart of cache hit per call (last 60), the fold call in amber, with a 90% guide line

Everything is read-only and computed by `foldweb.py` from `folds/state.json` and the journal's `model_call` rows.
Recovery is measured by **tail overhead**, not by hit percentage: the harness rewrites its ~130-token turn note
after every call, so `cached(k) = input(k−1) − overhead(k)`. The cache has recovered when that overhead is back to
ordinary (`max(3 × baseline, baseline + 300, 150)`), or when the hit is within 2 points of the pre-fold baseline.
A bare hit percentage cannot see this once the context shrinks (12K context, 1K new content reads 86% forever).
Measured: B0001 and B0002 each recovered in 1 call / 1 turn at an overhead of 130 against an allowance of 430.

The panel calls `/api/workbench/fold?session=<id>`; its 4 s polling stops when the tab is hidden, it follows
`freehand-session` / `freehand-state` events and hides itself when the session has no data. A FreeHand process
that started before the add-on was installed needs a restart to register the workbench action (the add-on registry
is cached per process).

## Screenshots and benchmarks

Real captures from FreeHand 0.1.5 running this add-on on the live session used to build it
(`20261220-143119-6ce192`: 1,104 model calls over 8.17 hours, 33 folds, 4 merges, model
`deepseek/deepseek-v4.1-flash-1214` at the `@preset/deep-cheap` preset).

**The Fold popover in the app** — last fold hit, context window, cache state, savings, history and alarms:

![The Fold popover in the FreeHand web app](docs/images/fold-panel.png)

**The CLI** (`fh-fold status`, `fh-fold verify`, `fh-fold selftest`), captured from a real terminal:

| `fh-fold status` | `fh-fold verify` |
|---|---|
| ![fh-fold status](docs/images/cli-status.png) | ![fh-fold verify](docs/images/cli-verify.png) |
| folds, stack, saved tokens, cache hit per call | every block, archive and index checked; fact-coverage warnings listed |

![fh-fold selftest](docs/images/cli-selftest.png)

**With and without the fold.** The without-fold side is a counterfactual built from the session's
journal: each call's input plus the tokens of every item that was folded before it would still be
in the prompt. Extra tokens are priced at the fitted cached-input rate, which is generous to the
without-fold side.

| metric | with Context Fold (measured) | without (counterfactual) |
|---|---:|---:|
| input tokens, last call | 32,542 | 2,087,963 |
| mean input tokens per call | 71,321 | 791,607 |
| calls over a 256K-token window | 0 | 694 of 1,104 (first at call 411) |
| cache hit, mean / last call | 90.6% / 93.6% | not modelled |
| cost of the 1,104 calls | $0.7609 | $1.7882 cached estimate; $30.0854 uncached bound |

![Context size per call, with and without the fold](docs/images/context-with-vs-without.png)

![Cumulative cost, with and without the fold](docs/images/cost-with-vs-without.png)

![Cache hit rate per call; amber marks follow folds](docs/images/cache-hit-per-call.png)

![Where the tokens went: folded raw, digest written, last call with and without fold, compaction estimate](docs/images/savings.png)

Full method, caveats and the raw sheets: [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md). The sheets are
in [`docs/data/`](docs/data/): `model-calls.csv` (1,104 rows), `folds.csv` (33 rows),
`summary.csv` (23 metrics) and the CLI transcripts in `docs/data/cli/`.

## Install

Install from the public repository (git is all it needs — no pip, no build step):

```
freehand addons install https://github.com/santera-pixel/context-fold
freehand addons doctor context-fold
fh-fold config                    # shows the resolved settings
fh-fold selftest                  # checks the runtime bridge on this FreeHand (expect: PASS, integration runtime)
```

`freehand addons install <url>` shallow-clones the repository into `~/.freehand/addons/context-fold`, reloads the
add-ons and writes the `fh-fold` launcher. Update later with `freehand addons update context-fold`; remove it with
`freehand addons remove context-fold` (the `folds/` folders of your sessions stay where they are).

Without git, copy this folder to `~/.freehand/addons/context-fold`, run `freehand addons doctor context-fold`, then
restart FreeHand (any `freehand` command also reloads the add-ons at start-up).

Only the Python standard library is used. `fh-fold` is written as a launcher into `~/.freehand/bin` by the add-on
system, which is on `PATH` inside FreeHand's bash tool.

Mute one session (all hooks become no-ops for it): `fh-fold disable` (touches `<session>/folds/DISABLED`), undo with
`fh-fold enable`.

## Settings

Defaults ← `$FOLD_CONFIG` ← add-on `config.json` ← `<session>/folds/config.json` (per-session override).

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | master switch |
| `budget_tokens` | `12000` | foldable raw span (estimated tokens) that makes a fold due |
| `min_fold_tokens` | `400` | never fold a span smaller than this |
| `remind_growth` | `1.2` | a second notice is only added after the span grew by this factor |
| `chars_per_token` | `4.0` | token estimate for non-ASCII-heavy text |
| `merge_hint_tokens` | `16000` | digest stack size that makes a tier-2 merge due |
| `digest_min_chars` | `120` | shortest digest accepted (unless `--force`) |
| `digest_target_words` | `[300, 900]` | the size the directive asks the model for |
| `gate_max_blocks` | `6` | safety valve: after this many consecutive refusals without a fold, let commands through again (`gate_bypass`) |
| `compact_veto_max` | `3` | consecutive compaction vetoes without a fold before FreeHand's compaction is allowed to run |
| `proactive_pct` | `85` | proactive fold: the context is this % full (harness context note, else estimate) → fold even under `budget_tokens` |
| `proactive_cap_pct` | `30` | proactive fold: a foldable span over this % of the window (never more than `budget_tokens`) is folded |
| `context_window` | `0` (auto) | context window in tokens; `0` reads `<session>/config.json` |
| `gate_allow` | `[]` | regexes (`re.search`) for commands that may always run, even while a fold is due |
| `gate_ttl_s` | `300` | a gate held this long from its first refusal expires: one command runs, then it re-arms |
| `auto_index` | `true` | append the deterministic fold index (requests, commands, paths, tool errors) under every digest |

## CLI

```
fh-fold status [--json]        what Fold sees: foldable span, kept exchange, blocks, merge due, counters
fh-fold apply [--dry-run]      fold the foldable span; digest on stdin (heredoc) or --digest/--digest-file
fh-fold merge B0001-B0002      tier-2 merge of adjacent blocks; digest on stdin
fh-fold show B0001             print a block or its archive header
fh-fold find PATTERN           search every archive line and block digest (--regex, --case-sensitive, --context N, --limit N, --json)
fh-fold verify [BLOCK]         audit digests, archives, raw copies, restorability and state (--json; rc 1 on problems)
fh-fold restore B0001          put a fold block's raw items back in place of the block (a merge holding it is unwrapped first)
fh-fold undo                   restore the block produced by the most recent fold or merge
fh-fold selftest [--json]      check the runtime wrappers, manifest hooks, fh-fold on PATH, and both behaviours
fh-fold enable | disable       unmute / mute this session
fh-fold config                 resolved settings and where they came from
```

`--session DIR` (before or after the command; with `freehand fold` put it after, e.g. `freehand fold status --session DIR`) — or nothing at all: `$FREEHAND_SESSION` is set by FreeHand for every
bash command the model runs.

## Autonomy (0.7.0)

Three things Fold now decides on its own:

- **Image attachments are not requests.** `freehand see` appends a user item whose text is only bare image file
  names (`shot.png`, `a.png; b.png`, cut at 400 chars) next to the image parts. Fold classifies that shape
  (`is_attachment`) and excludes it from `is_request`, so a screenshot no longer moves the fold cut: the cut stays
  on the real request before it and the screenshot stays in the kept raw tail. A user message with prose and an
  image is still a request.
- **Proactive fold.** Besides `budget_tokens`, a fold is due when the harness's own context note
  (`[harness] turn … context X / Y tokens`) shows the window is `proactive_pct`% full, or when the foldable span
  is over `proactive_cap_pct`% of the window (capped at `budget_tokens`). The window comes from `context_window`,
  else `<session>/config.json`; when the context note is older than the newest block, Fold falls back to its own
  estimate. The notice, the gate refusal and the compaction veto all state the reason in their text.
- **Gate hardening.** The pre_bash gate fails open by construction: a broken `foldlib` import or a missing
  `fh-fold` (PATH, `FH_FOLD_BIN`, or `~/.freehand/bin`) makes `hook.py` exit 0; `FH_FOLD_GATE=0` is a runtime kill
  switch; `gate_allow` regexes always pass (e.g. `["^ls( |$)", "git status"]`); and a gate held longer than
  `gate_ttl_s` expires — one command runs, the streak resets, the gate re-arms.

## Recall, verify and alarms (0.8.0)

- **`fh-fold find PATTERN`** searches every `folds/*.md` archive line by line and then the block digests in the
  transcript. An archive hit prints the path and the archive's own line number (`folds/B0016.md:000246  [B0016]
  item 10 · assistant`), optional context lines (`--context N`), the matching line (cut at 240 chars with an
  ellipsis), and a footer with the exact `sed -n '<line>p'` for the full line and `fh-fold show <BLOCK>` for the
  whole block. Digest hits print `B0005 digest:4` with a `show` hint. `--regex` (an invalid regex is an error),
  `--case-sensitive`, `--limit N` (default 40, a "limit reached" note when truncated), `--json`.
- **`fh-fold verify [BLOCK]`** audits the visible stack: per block the digest is non-empty (a short one is a
  warning), the archive exists and is non-empty, the raw copy `folds/<id>.json` exists (missing for a fold block is
  a warning — folded before 0.6.0; missing for a merge is a problem), the raw block id matches, merge raw ids and
  blocks line up, fold raw items pass `verify_items` (`restorable yes/no`), and `state.json` records the block.
  Orphan `.md` / `.json` files under `folds/` are warnings. Exit code 0 = OK, 1 = problems; `--json` for machines.
- **Alarms.** `folds/state.json` keeps the last 100 events under `alarms`: `gate` (a command refused),
  `gate_bypass` (the TTL or the `gate_max_blocks` cap let one command through), `nudge` / `merge_nudge` (a notice
  was appended), `compact_defer` (a compaction was vetoed). `fh-fold status` prints `alarms: N (kinds) · last …`
  and a `health:` line when a block has a problem.
- **Panel history.** `/api/workbench/fold` also returns `history` (last 20 folds and merges, chronological: op,
  block, at, items, tokens, digest chars, archive, hit / baseline hit / recovered for folds, merged ids for
  merges), `alarms` (`total`, `by_kind`, `recent`, `last`) and `health` (`ok`, `problems`).

## Recall facts, cache state and savings (0.9.1)

- **Digest facts check.** `fh-fold verify` splits each block at its fold index and checks the digest against the
  facts the index already recorded: every user request in the span (a distinctive word of it), every path
  mentioned (the path or its basename) and every tool error reported. A missing fact is a warning
  (`facts 7/11` on the row, `digest does not mention N of M index fact(s): …`), never a problem, because a digest
  is prose; merged blocks carry no fact check and neither do folds whose index listed no facts.
- **What to keep.** The `[fold]` notice lists the same facts (`The fold index will carry these facts - make sure
  your digest mentions them:`), and the compaction note and the gate refusal add one short
  `Keep in the digest: “request” · paths a, b · error “…”` line, so the model knows before writing. The gate
  reason stays under the hook's 1000-character limit. The capability line now advertises `fh-fold show`,
  `fh-fold find` and `fh-fold verify`.
- **Cache state and savings in the panel.** `/api/workbench/fold` adds `cache` (`warm` when the last model
  call's cache hit was at least 80 %, `cool` from 30 %, otherwise `cold`; with hit, calls and time) and `savings`
  (`folded_tokens` still held in folded blocks, `stack_tokens` of their digests, `saved_tokens`, `saved_pct`,
  `compaction_est_tokens` = 10 % of the folded text, `vs_compaction_tokens` = that estimate minus the stack). The
  popover draws two rows: `cache warm · last call hit 97.5%` and
  `savings 412K tok · 96.3% of 428K folded · stack 16K · 27K tok under the estimate`.
- **Slow recovery alarm.** When a fold's recovered read only comes back after more than 3 calls, the panel
  records one `slow_recovery` alarm per block (`recovery_alarmed` in `folds/state.json` prevents repeats from the
  4-second poll); it appears in the popover alarm box and in `fh-fold status`.
- **Real-session soak.** `python tools/soak.py --copy-of <session dir>` copies a real session (transcript,
  `folds/`, `.state/`, `log/journal.jsonl`, `config.json`) into a temp folder, restores one real folded block
  byte-for-byte from its raw copy, then runs the usual random folds, merges, restores and undos on the copy with
  the same invariants and restores everything at the end. The live session `20261220-143119-6ce192` ran 60
  cycles clean: 7 real blocks copied, M0003 restored from its raw copy, 20 folds, 13 merges, 18 restores,
  7 undos, 12 verifies, 12 `find` probes, 352 of 352 markers back.

## Restore and undo (0.6.0)

Every fold and merge now writes a raw copy beside its archive: `folds/B0001.json` holds the exact items the block replaced (`folds/M0001.json` holds the merged blocks). `fh-fold restore B0001` puts them back in place of the block; if B0001 was swallowed by a merge, the merge is unwrapped first (nested merges too). `fh-fold undo` picks the last fold/merge still in the transcript and restores it; a restore is itself recorded in `folds/state.json` history so a second `undo` walks further back. `--dry-run` shows the effect and writes nothing.

Writes are now atomic and exclusive: `folds/.lock` (msvcrt on Windows, flock elsewhere) serializes apply/merge/restore, and apply/merge re-read the transcript under the lock, refusing with "the transcript changed while folding" if it moved. Order inside the lock is raw copy → archive → transcript → state, each via temp file + rename, so a kill at any point leaves either the old transcript or the new one and undo falls back to the last block with a raw copy if the state row was lost. Blocks folded before 0.6.0 have no raw copy: `fh-fold restore` says so and points at `folds/<block>.md` / `fh-fold show`.

## Measured on live runs

DeepSeek V4.1 Flash on Fireworks through OpenRouter (`@preset/deep-cheap`), real FreeHand headless turns with the bash
tool. Numbers come from the harness trace (`<home>/trace/<session>/requests.jsonl`).

**Ten-turn run, default settings** (budget 12,000 / merge 16,000; session `20261220-173941-f226a9`):

| | |
|---|---|
| turns / requests | 10 / 33 |
| context | 5.4K → 18.5K → **fold** → 6.6K → 17.9K → **fold** → 7.8K → 10.2K |
| folded | 14,173 tokens → block B0001 (4,764 chars); 17,267 tokens → block B0002 (3,758 chars) |
| archives | `folds/B0001.md` 755 lines, `folds/B0002.md` 443 lines |
| input | 368,377 tokens, **322,788 cached (87.6%)** — 95–96% at steady state, 25.6% and 40.4% on the two fold requests |
| output | 19,281 tokens (includes the two digests) |
| estimated cost | **$0.0097** for the whole session |
| gate refusals | 2 (one per fold), no bypasses, transcript integrity check OK |

**Turn-by-turn on the fold boundary:** the fold request keeps `keep=1` (system message only) and re-reads the new
block + the exchange; the very next request keeps everything (`keep=10`, 85.4%), and hit rate climbs back to 95–96%
within two calls. On a later fold `keep=2` and 3,156 cached tokens — the earlier block stayed cached byte for byte.

**Tier-2 merge** (session `20261220-172859-fe0c57`, low thresholds to force it): `fh-fold merge B0001-B0002` →
`M0001`, then `merge M0001 B0003` → `M0002`. Merge requests show `keep=1` (full re-read from the top) once, then
95.3% → 97.1% on the next two calls. Merging is the only operation that touches the head of the stack.

**Folding a live session three times** (this one, `20261220-143119-6ce192`, default settings, telemetry read
back from the panel):

| block | items | folded | digest | fold call | hit vs baseline | extra miss | extra cost | back after |
|---|---|---|---|---|---|---|---|---|
| B0001 | 171 | 127,417 tok | 5,461 chars | call 381 · turn 373 | 3.1% vs 98.9% | 60,334 tok | $0.003728 | 1 call / 1 turn (98.1%, overhead 130) |
| B0002 | 162 | 141,958 tok | 6,869 chars | call 411 · turn 403 | 32.7% vs 99.2% | 6,895 tok | $0.000136 | 1 call / 1 turn (94.6%, overhead 130) |
| B0003 | 95 | 102,724 tok | 5,262 chars | call 441 · turn 433 | 47.4% vs 97.9% | 5,196 tok | $0.000069 | 1 call / 1 turn (90.2%, overhead 164) |

The first fold is the expensive one (the context fell 165K → 64K, so most of the old prompt was rewritten by
definition); by the third, the blocks before the new digest were already cached and only 5.2K tokens were paid
extra. The allowance was 430 tokens of tail overhead in every case.

**Prompt-cache shape probe** (direct API calls, same model/provider, 31,271-token base):

| Shape | input | cached | hit |
|---|---|---|---|
| first call | 31,271 | 0 | 0% |
| append-only | 31,280 | 31,142 | 99.6% |
| fold (head kept, tail replaced) | 10,835 | 10,634 | 98.1% |
| compaction-style rewrite | 114 | 0 | 0% |
| re-append after fold | 31,280 | 31,150 | 99.6% |

**Digest quality**: two independent A/B runs — FreeHand's own compaction summarizer kept 14/15 planted facts; an
in-band digest written under the directive kept 15/15 (and 14/15 on a second span, the miss being a comma-less
spelling). Both live sessions' digests carried the facts asked about in recall-only turns.

Details, trace tables and the probe scripts are in `docs/VERIFICATION.md`; the reasoning behind each choice is in
`docs/DESIGN.md`.

## Safety and failure modes

- **Tool-call pairs are never split** — `verify_items` refuses any result that would leave a tool call without its
  result (or the reverse).
- **Empty or tiny digests are refused** (`digest_min_chars`, `--force` to override). A first in-band attempt once
  came back empty because reasoning ate a small output budget; the harness reports that refusal to the model as a
  normal tool error and the model retries.
- **The archive is written before the transcript**, atomically (temp file + replace). Archive line numbers are
  stable: `grep -n "pattern" folds/B0001.md`, `sed -n '120,180p' folds/B0001.md`.
- **The gate cannot lock a model out of bash** — after `gate_max_blocks` consecutive refusals without a fold, the
  gate lets the command through and counts a `gate_bypass`.
- **Fold commands always pass the gate** (`fh-fold …`, also behind `VAR=1` or `./` prefixes).
- **Hooks never fail a turn** — any unexpected error in a hook exits 0 silently.
- **Per-session mute** — `fh-fold disable` writes `<session>/folds/DISABLED`; every hook returns immediately.
- **Old sessions are never touched** — the transcript is edited only when the hooks run for that session.

## Files

| File | Purpose |
|---|---|
| `addon.json` | manifest: `pre_bash`, `post_turn`, `on_session_start`, `before_compaction` hooks, `fh-fold` launcher, web assets |
| `addon.py` | registration: installs the runtime bridge, capability line, `freehand fold` command and the `fold` workbench action |
| `corebridge.py` | the runtime bridge: `session.refresh_capabilities`, `hooks.attach`, `Agent.compact_context` wrappers (fail-open), the in-flight write guard, static integration detection and `selftest()` |
| `foldlib.py` | the engine: analysis, fold, merge, raw copies + restore + undo, locking, archive rendering, notices, gate, status (stdlib only) |
| `fold.py` | `fh-fold` command line |
| `hook.py` | the four hook entry points (reads the JSON event on stdin) |
| `foldweb.py` | Fold telemetry: journal `model_call` rows + fold state → the panel payload (`/api/workbench/fold`) |
| `web/fold-panel.js` · `.css` | the chip under the composer and its popover |
| `config.json` | default settings |
| `tools/soak.py` | seeded randomized soak test: random folds/merges/restores/undos, marker conservation, splice exactness, verify/panel invariants |
| `tools/session_report.py` | stdlib report: a session's journal + fold state → `model-calls.csv`, `folds.csv`, `summary.csv` (measured vs without-fold estimate) |
| `tools/make_charts.py` | renders the four with/without charts from `docs/data/` (matplotlib) |
| `tools/make_cli_images.py` | renders CLI transcripts to PNG cards (Pillow) |
| `.github/workflows/ci.yml` | CI: unit suite + 40-cycle soak on Ubuntu, Windows, macOS × Python 3.10–3.13 |
| `CHANGELOG.md` | release notes |
| `tests/test_foldlib.py` · `tests/test_foldweb.py` · `tests/test_index.py` | engine, telemetry and fold-index tests (no FreeHand, no network) |
| `tests/test_recall.py` | 23 tests: `find`, `verify`, alarms, `find`/`verify` CLI |
| `tests/test_hook.py` | 5 tests: hook entry points fail open, gate refusal payload, import without fh-fold |
| `tests/test_soak.py` | 4 tests: ids are never reused after restore/undo, `used_ids`, soak tool runs clean |
| `tests/test_restore.py` | 24 tests: fold/merge round trip exact, restore inside (nested) merges, undo chain + stale-history fallback, no/corrupt raw copy, crash simulations, lock exclusion, concurrent apply, status `can_undo` |
| `tests/test_corebridge.py` | 21 bridge tests: 19 with stand-in modules, 2 against the real installed FreeHand (registry installs the wrappers; `hooks.attach` + `Agent.compact_context` run the real hook subprocess on a temp session) |
| `patches/freehand-0.1.5-context-fold.patch` | optional: the same three core changes as a file patch (frozen prompt head on resume, `before_compaction` hook, compaction deferral) |
| `docs/DESIGN.md` | why the fold is shaped this way |
| `docs/VERIFICATION.md` | the measurements behind the numbers above |
| `docs/BENCHMARKS.md` | with and without Context Fold: method, headline table, caveats |
| `docs/data/` | the sheets behind the benchmarks: `model-calls.csv`, `folds.csv`, `summary.csv`, `cli/*.txt` |
| `docs/images/` | screenshots and charts used in this README: panel, CLI, four with/without charts |

Run the tests with `python -m unittest discover -s tests` from this folder.

## Release, CI and the soak (0.9.0)

- **Public repository**: <https://github.com/santera-pixel/context-fold>, tags `v0.2.0` … `v0.9.0`, release notes in
  [CHANGELOG.md](CHANGELOG.md). Install and update go through `freehand addons install <url>` and
  `freehand addons update context-fold`.
- **CI** (`.github/workflows/ci.yml`): every push and pull request runs the unit suite
  (`python -m unittest discover -s tests -v`) and a 40-cycle seeded soak on Ubuntu, Windows and macOS with Python
  3.10–3.13. Everything is standard library, so there is no install step; the two live-bridge tests skip themselves
  where the `freehand` package is not importable.
- **Soak** (`tools/soak.py`, standard library): a seeded synthetic session driven through random exchanges, folds,
  merges, restores and undos. Every few steps it checks that no written marker was lost (transcript, `folds/*.md` or
  `folds/*.json`), that `verify` is ok with no warnings, that `block_health` is ok, that `status` and the panel
  payload build, that fold / merge / restore / undo splice the transcript exactly, and that `find` reaches markers
  that live only in an archive; at the end it restores every block and checks that every marker is back in the
  transcript. `python tools/soak.py` (60 cycles, about 3 s, seed 20261220); options `--cycles N`, `--seed S`,
  `--keep`, `--verbose`, `--copy-of <session dir>` (run the same sequence on a temp copy of a real session and
  restore one of its real blocks from its raw copy first); exit 1 on any violation.
- **Found by the soak**: block ids used to be reused after a restore or undo, so folding again overwrote the old
  archive and raw copy. `used_ids()` now takes the next id from the transcript plus every block recorded in
  `folds/state.json`, so B0001 or M0001 is never issued twice in a session.

## Session titles (1.0.1)

FreeHand shows a session with no stored `title` under the first user message of `transcript.json`. A fold replaces
that message with the `[fold block …]` header, which made folded sessions appear in the sidebar as
`[fold block B0001] folded 48 items …`. Before writing a fold or a merge, `ensure_session_title()` now stores the
person's real first line (first line of the first `messages.json` record, clipped to 80 chars at a word, as
FreeHand's own titles are) in `session.json` as `title`. An existing title is never changed, and a session with no
`messages.json` is left alone.

## 1.0.0 criteria

Context Fold moves from 0.9.x to 1.0.0 when all six hold. All six held at tag `v1.0.0` (2026-12-20); the evidence
for each is in [docs/VERIFICATION.md](docs/VERIFICATION.md) section 15.

1. **Nothing is lost** — the synthetic soak and the `--copy-of` real-session soak restore every block and every
   written marker is back in the transcript; `verify` reports no problems.
2. **Reversible in practice** — `restore` and `undo` round-trip a real folded block byte-for-byte from its raw
   copy, and ids are never reused (an earlier archive and raw copy stay byte-identical after fold → restore →
   fold).
3. **Recall works** — `find` reaches any folded text by archive line, `show` prints a whole block, `verify`
   flags missing archives, raw copies and digest facts; the capability line and the fold/compaction/gate
   directives tell the model to use them and what to keep.
4. **Visible** — the Fold panel in the live app shows history, cache state, savings against compaction, alarms
   and health.
5. **Bounded and documented** — gate, proactive fold, compaction veto, alarms and the panel payload have tests,
   and README, DESIGN, VERIFICATION and CHANGELOG describe the code at the release tag.
6. **Shipping** — the public repository, the CI matrix (3 OS × 4 Python versions) and install/update from the
   GitHub URL are green at the tagged commit.

## Known limits

- The gate only fires when the model calls **bash**. A turn with no bash tool call is folded on the next request that
  does call it (or by the end-of-turn notice in the interactive UI).
- A fold costs one cache re-read of the new digest + the live exchange; a merge costs one re-read from the top. With
  the default thresholds that is ~$0.0005 per fold and ~$0.0008 per merge at this session size.
- Digests are written by the main model in its normal reply, so a fold adds its digest's output tokens
  (~0.0003–0.0005 $ per fold) — far less than a separate summarizer call on the same context would cost.
- Folding cannot help against a provider that does not pin caches; it only makes the prompt head stable enough to
  hit when the provider does.
- The frozen prompt head and the compaction veto rely on the stock function shapes of FreeHand 0.1.5
  (`refresh_capabilities(d, cwd, project)`, `hooks.attach(agent, session_dir, cwd)`, `Agent.compact_context(*, force)`).
  If a future FreeHand renames or reshapes them, the wrapper fails open (folding still works, `prompt.md` is
  rewritten on a capability change again, compaction is not deferred); `fh-fold selftest` and `fh-fold status`
  report which wrappers are live and the integration mode.
- The bridge installs when the add-on loads in a process; every `freehand` command loads add-ons at start-up. A
  process that imports `freehand.control` / `freehand.ui` directly without the CLI is covered by the in-flight
  write guard (resume note + compaction hook wired on that agent).
- Shell-free turns (no bash call) are still folded by the end-of-turn notice, and an attached image message
  (`freehand see`) counts as a user request, so it moves the fold cut to just after itself.
- Which items are foldable is decided by transcript shape only (user request, assistant text, tool call with
  its result, note), not by reading their meaning.
- Digest fact coverage is a warning, not a guarantee: on live sessions digests mentioned about half the index
  facts (`facts 11/21`, `12/20`); every fact is still in the searchable archive.

MIT licensed.
