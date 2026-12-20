# Context Fold — verification

Everything below was measured on the machine that built the add-on, against DeepSeek V4.1 Flash on Fireworks through
OpenRouter (`@preset/deep-cheap`, `reasoning.effort: max`, provider pinned to Fireworks). The tables are computed
from the harness trace files (`<home>/trace/<session>/requests.jsonl`).

## 1. Prompt-cache shape probe (direct API calls)

Same model and provider, 31,271-token base conversation, one change per call:

| Shape | input | cached | hit |
|---|---:|---:|---:|
| C1 first call | 31,271 | 0 | 0% |
| C2 append-only | 31,280 | 31,142 | 99.6% |
| C3 fold shape: same head, last exchange replaced by a digest | 10,835 | 10,634 | 98.1% |
| C4 compaction shape: transcript replaced by a summary | 114 | 0 | 0% |
| C5 re-append after the fold | 31,280 | 31,150 | 99.6% |

What this establishes: keeping the head and replacing the tail keeps the cache; rewriting the head does not.

## 2. Digest A/B

A 15-fact synthetic span (including FreeHand's compaction `FORMAT` instructions) was summarized both ways:

| Summarizer | planted facts kept | digest size | notes |
|---|---:|---:|---|
| FreeHand compaction prompt (separate call) | 14/15 | 2,532 chars | |
| in-band digest under the `[fold]` directive | 15/15 | 3,126 chars | 1,406 output tokens incl. reasoning |

Trap found and handled: the first in-band run returned an **empty** digest because a small `max_tokens` was eaten by
reasoning (`finish_reason: length`). FreeHand sends no `max_tokens` in its frame, so the default applies; `fh-fold`
still refuses digests shorter than `digest_min_chars` (120) unless `--force`.

## 3. Compliance: where the directive has to be

Replayed trace request bodies against the live endpoint with the directive inserted at different positions:

| Placement | Followed? |
|---|---|
| user-role notice buried as item 16 of 20 (5 wordings) | no, 5 of 5 |
| same notice as a system-role message in place | no |
| rule appended to the existing system prompt | no |
| **notice as the last message** | **yes** |
| **notice just before the new user request** | **yes** |
| **notice just after the new user request** | **yes** |
| **notice prepended into the user request** | **yes** |
| **blocked-tool-result refusal (`bash: blocked by hook: …`)** | **yes** |

This is why the add-on uses `post_turn` / `on_session_start` notices (appended last) *and* the `pre_bash` gate
(refusal result), and nothing else.

## 4. Session A — ten turns at default settings (`20261220-173941-f226a9`)

Project: a small synthetic repo (source files, notes, 180-row CSV). Ten prompts over bash: survey, read and write
`ARCHITECTURE.md`, compute ledger stats, write `src/report.py` + unittest, generate `data/big.log` (4,000 lines,
86,893 bytes), recall facts from memory only, write `RELEASE_NOTES.md`, AST-check constants, append history, write
`HANDOFF.md`.

- 10 turns, 33 requests, 125 s wall clock total, all exit 0.
- 2 folds: 14,173 tokens → `B0001` (4,764-char digest), 17,267 tokens → `B0002` (3,758-char digest).
- Archives: `folds/B0001.md` 755 lines, `folds/B0002.md` 443 lines.
- Gate refusals: 2 (one per fold); no bypasses; `verify_items` on the final transcript: OK.
- Context: 5.4K → 18.5K → fold → 6.6K → 17.9K → fold → 7.8K → 10.2K.

| n | turn | keep | add | items | input | cached | hit | out | |
|--:|--:|--:|--:|--:|--:|--:|--:|--:|---|
| 1 | 1 | 0 | 2 | 2 | 5,357 | 16 | 0.3% | 295 |  |
| 2 | 2 | 2 | 3 | 5 | 5,882 | 5,228 | 88.9% | 179 |  |
| 3 | 3 | 5 | 3 | 8 | 6,388 | 5,752 | 90.0% | 169 |  |
| 4 | 4 | 8 | 3 | 11 | 6,991 | 6,258 | 89.5% | 203 |  |
| 5 | 5 | 11 | 3 | 14 | 7,333 | 6,862 | 93.6% | 544 |  |
| 6 | 6 | 14 | 3 | 17 | 7,983 | 7,204 | 90.2% | 166 |  |
| 7 | 7 | 17 | 3 | 20 | 12,753 | 7,854 | 61.6% | 919 |  |
| 8 | 8 | 20 | 3 | 23 | 15,113 | 12,624 | 83.5% | 1,228 |  |
| 9 | 9 | 23 | 3 | 26 | 16,425 | 14,984 | 91.2% | 533 |  |
| 10 | 10 | 26 | 3 | 29 | 17,113 | 16,296 | 95.2% | 412 |  |
| 11 | 11 | 29 | 3 | 32 | 17,615 | 16,984 | 96.4% | 657 |  |
| 12 | 12 | 32 | 3 | 35 | 18,486 | 17,486 | 94.6% | 2,215 |  |
| 13 | 13 | 1 | 9 | 10 | 6,620 | 1,696 | 25.6% | 585 | rewrite (fold/merge) |
| 14 | 14 | 10 | 3 | 13 | 7,599 | 6,490 | 85.4% | 335 |  |
| 15 | 15 | 13 | 3 | 16 | 8,032 | 7,470 | 93.0% | 735 |  |
| 16 | 16 | 16 | 3 | 19 | 8,898 | 7,902 | 88.8% | 133 |  |
| 17 | 17 | 19 | 3 | 22 | 9,124 | 8,768 | 96.1% | 299 |  |
| 18 | 18 | 22 | 3 | 25 | 9,571 | 8,994 | 94.0% | 129 |  |
| 19 | 19 | 25 | 3 | 28 | 9,787 | 9,442 | 96.5% | 287 |  |
| 20 | 20 | 28 | 3 | 31 | 10,153 | 9,658 | 95.1% | 889 |  |
| 21 | 21 | 31 | 3 | 34 | 11,125 | 10,024 | 90.1% | 264 |  |
| 22 | 22 | 34 | 3 | 37 | 11,472 | 10,996 | 95.9% | 317 |  |
| 23 | 23 | 37 | 3 | 40 | 12,880 | 11,342 | 88.1% | 508 |  |
| 24 | 24 | 40 | 3 | 43 | 13,783 | 12,750 | 92.5% | 1,773 |  |
| 25 | 25 | 43 | 3 | 46 | 15,837 | 13,654 | 86.2% | 418 |  |
| 26 | 26 | 46 | 3 | 49 | 16,387 | 15,708 | 95.9% | 699 |  |
| 27 | 27 | 49 | 3 | 52 | 17,167 | 16,258 | 94.7% | 558 |  |
| 28 | 28 | 52 | 3 | 55 | 17,939 | 17,038 | 95.0% | 2,291 |  |
| 29 | 29 | 2 | 9 | 11 | 7,813 | 3,156 | 40.4% | 274 | rewrite (fold/merge) |
| 30 | 30 | 11 | 3 | 14 | 8,335 | 7,684 | 92.2% | 124 |  |
| 31 | 31 | 14 | 3 | 17 | 8,537 | 8,206 | 96.1% | 676 |  |
| 32 | 32 | 17 | 3 | 20 | 9,725 | 8,408 | 86.5% | 267 |  |
| 33 | 33 | 20 | 3 | 23 | 10,154 | 9,596 | 94.5% | 200 |  |
| **total** | | | | | **368,377** | **322,788** | **87.6%** | **19,281** | |

Estimated cost with Fireworks prices (uncached $0.075/M, cached $0.0015/M, output $0.30/M): **$0.0097**.
Output tokens include the two digests and the model's reasoning.

## 5. Session B — low-threshold stress run (`20261220-172859-fe0c57`)

Same idea, deliberately tight budgets (`folds/config.json`: `budget_tokens` 2,500, `merge_hint_tokens` 2,500) to force
four folds and two tier-2 merges in eight turns:

- folds: `B0001` (15,960 tok → 4,969 chars), `B0002` (10,513 → 4,900), `B0003` (3,310 → 5,565), `B0004` (4,501 → 4,422)
- merges: `M0001` (B0001+B0002 → 5,243 chars), `M0002` (M0001+B0003 → 6,143 chars)
- gate refusals: 5; notices: 2 (both folded away later)
- archives: B0001 774 lines, B0002 341 lines, plus one per merge.

| n | turn | keep | add | items | input | cached | hit | out | |
|--:|--:|--:|--:|--:|--:|--:|--:|--:|---|
| 1 | 1 | 0 | 2 | 2 | 5,352 | 18 | 0.3% | 265 |  |
| 2 | 2 | 2 | 4 | 6 | 5,869 | 5,222 | 89.0% | 226 |  |
| 3 | 3 | 6 | 4 | 10 | 6,583 | 5,740 | 87.2% | 154 |  |
| 4 | 4 | 10 | 3 | 13 | 6,873 | 6,454 | 93.9% | 147 |  |
| 5 | 5 | 13 | 3 | 16 | 7,124 | 6,744 | 94.7% | 331 |  |
| 6 | 6 | 16 | 6 | 22 | 13,071 | 6,992 | 53.5% | 1,461 |  |
| 7 | 7 | 22 | 3 | 25 | 14,668 | 12,942 | 88.2% | 523 |  |
| 8 | 8 | 25 | 3 | 28 | 15,296 | 14,538 | 95.0% | 1,374 |  |
| 9 | 9 | 28 | 3 | 31 | 17,372 | 15,166 | 87.3% | 388 |  |
| 10 | 10 | 31 | 3 | 34 | 17,838 | 17,680 | 99.1% | 991 |  |
| 11 | 11 | 34 | 3 | 37 | 19,043 | 17,708 | 93.0% | 2,733 |  |
| 12 | 12 | 1 | 9 | 10 | 7,474 | 1,696 | 22.7% | 576 | rewrite (fold/merge) |
| 13 | 13 | 10 | 3 | 13 | 9,599 | 6,016 | 62.7% | 558 |  |
| 14 | 14 | 13 | 3 | 16 | 10,949 | 9,470 | 86.5% | 513 |  |
| 15 | 15 | 16 | 3 | 19 | 11,568 | 10,820 | 93.5% | 525 |  |
| 16 | 16 | 19 | 3 | 22 | 12,179 | 11,438 | 93.9% | 229 |  |
| 17 | 17 | 22 | 3 | 25 | 12,622 | 12,050 | 95.5% | 1,849 |  |
| 18 | 18 | 2 | 9 | 11 | 7,329 | 3,166 | 43.2% | 150 | rewrite (fold/merge) |
| 19 | 19 | 11 | 3 | 14 | 7,602 | 7,200 | 94.7% | 222 |  |
| 20 | 20 | 14 | 3 | 17 | 7,919 | 7,472 | 94.4% | 683 |  |
| 21 | 21 | 17 | 3 | 20 | 8,816 | 7,790 | 88.4% | 1,810 |  |
| 22 | 22 | 3 | 9 | 12 | 9,500 | 4,664 | 49.1% | 223 | rewrite (fold/merge) |
| 23 | 23 | 12 | 3 | 15 | 9,916 | 9,370 | 94.5% | 246 |  |
| 24 | 24 | 15 | 4 | 19 | 10,398 | 9,786 | 94.1% | 1,880 |  |
| 25 | 25 | 1 | 21 | 22 | 11,071 | 0 | 0.0% | 147 |  |
| 26 | 26 | 22 | 3 | 25 | 11,432 | 10,942 | 95.7% | 1,446 |  |
| 27 | 27 | 3 | 13 | 16 | 10,658 | 4,942 | 46.4% | 170 | rewrite (fold/merge) |
| 28 | 28 | 16 | 3 | 19 | 11,051 | 10,528 | 95.3% | 1,926 |  |
| 29 | 29 | 1 | 21 | 22 | 11,771 | 1,700 | 14.4% | 136 |  |
| 30 | 30 | 22 | 3 | 25 | 11,989 | 11,642 | 97.1% | 42 |  |
| **total** | | | | | **322,932** | **249,896** | **77.4%** | **21,924** | |

Reading the rows: after a fold `keep` drops to 1 (system only) or 2–3 (system + older blocks) and the hit rate dips;
the next calls re-pin. After a merge the hit rate drops to 0–14% for exactly one request (the stack was rewritten
at the head), then 95%+ again.

## 6. Data integrity checks

- After every fold/merge in both sessions, `verify_items` accepts the result: no tool call is separated from its
  result, every non-tool message has content.
- Fact retention in the digests: the serious-run `B0002` digest names the project code, ledger totals, all 7
  constants, the `src/report.py` signature, `data/big.log`'s size and sha256, the documents written and the open
  question. Its archive (`grep -n`) still returns the raw lines.
- Recall-only turns answered from the blocks alone (no file reads) were correct in both sessions.
- The FreeHand journal shows the harness adopting each edit: `transcript_edit` entries with the item counts it read
  and the items of the current turn it kept.

## 7. Live session folding three times + compaction handover + panel UI

**Session `20261220-143119-6ce192`** (this session, default settings, 0.3.x add-on with the core patch; numbers read
back from `foldweb.panel`):

| block | items | folded | digest | fold call | hit vs baseline | extra miss | extra cost | recovered |
|---|---|---|---|---|---|---|---|---|
| B0001 | 171 | 127,417 tok | 5,461 chars | call 381 · turn 373 | 3.1% vs 98.9% | 60,334 tok | $0.003728 | 1 call / 1 turn, hit 98.1%, overhead 130 |
| B0002 | 162 | 141,958 tok | 6,869 chars | call 411 · turn 403 | 32.7% vs 99.2% | 6,895 tok | $0.000136 | 1 call / 1 turn, hit 94.6%, overhead 130 |
| B0003 | 95 | 102,724 tok | 5,262 chars | call 441 · turn 433 | 47.4% vs 97.9% | 5,196 tok | $0.000069 | 1 call / 1 turn, hit 90.2%, overhead 164 |

Tail allowance in all three: 430 tokens. Context after B0001: 165K → 64K; after B0003: 48.2K used of 256K (81.2%
left). Every `verify_items` check passed.

**Compaction handover** (session `20261220-175458-69430a`, `compaction: {enabled: true, threshold_tokens: 3000,
reserve_tokens: 16384, keep_recent_tokens: 1000}`): journal `compaction_deferred {turn: 4, tokens: 5330,
limit: 3000, note_chars: 592}`, then a `transcript_edit` 11 → 3 items, the model folded 9 items into B0001 (812
chars); the two later compactions that did run (`compaction_failed`, "summary would not reduce the context") met
nothing foldable. `compact_vetoes` reset on every apply/merge.

**Fold panel** (foldweb + `web/fold-panel.js`): panel payload matched the journal row for row. Headless Chrome over
the throwaway `freehand web --port 8791` with the session hash: chip `Fold 2 · 77% ctx left` at [398, 810, 135,
23] directly under the composer (composer [392, 710, 760, 94]); click → popover [398, 452, 336, 344] reading
"2 folds · 2 gate blocks | folds 2 budget 12.0K tok | last fold hit 33% B0002 · 142.0K tok folded | missed by fold
6.9K tok +$0.0001 · was 99.2% hit | hit back after 1 turn 1 call after the fold | context window 58.0K / 256.0K ·
198.0K left (77%) | call 390 … call 437 | 90%", 48 chart bars with the fold call in amber; Escape and an outside
pointerdown both hide it. Two bugs found and fixed on the way: the root was visible before data (`[hidden]` lost to
`#cf-panel{display:flex}`; now `root.hidden` + `#cf-panel[hidden]{display:none}`), and a null context window drew
"— ctx left" (now the percentage is omitted). Screenshots: `C:/Users/Santera/AppData/Local/Temp/cfpop-open.png`.

**Tests**: 55 offline (38 engine + 17 `test_foldweb.py`: baseline/extra miss by median, recovery by tail overhead
when the hit cannot reach baseline, provider blip not counted as recovery, pending vs never-recovered, fold after
last call, stop at the next fold, series cap and fold marks, null window, muted/no state, unknown session).

## 8. Fold index, heredoc guard, status telemetry (0.4.0)

- `tests/test_index.py` (12 tests): request/command/path/error extraction on a synthetic span (URLs excluded,
  Windows path kept, only the first line of a multi-line command, repeats counted); render caps (12 requests, 8
  commands, 15 paths, 5 errors) and the "+N more" tails; `auto_index: false` leaves the block exactly as before;
  a fold block is digest + blank line + index, `stats.index_chars` > 0 and the receipt says so; a merged block's
  index lists both merged headers; a digest containing a line that is exactly `FOLDDIGEST`, `FOLDMERGE` or
  `  FOLDDIGEST  ` is refused with the heredoc message and nothing is written; the markers in prose fold fine;
  status reports "last fold B0001: its call hit 20.0% vs 99.0% baseline … back after 1 call(s)" and
  "context window: 32.0K / 128.0K tokens used · 75.0% left", and stays silent without folds/journal.
- Whole suite: 67 offline tests, all passing (`python -m unittest discover -s tests`).
- Live status on this session after B0003 (read back through the same code path):
  `last fold B0003: its call hit 47.4% vs 97.9% baseline · extra miss 5196 tok · +$0.000069 · back after 1 call(s)
  / 1 turn(s) (hit 90.2%, overhead 164 <= allow 430)` and `context window: 91.2K / 256.0K tokens used · 64.4% left`.
- The directives (post_turn notice, pre_bash gate, compaction handoff) now say the factual index is appended, so
  the model spends its digest on decisions and results; the gate text stays under the harness's 1000-char limit
  (asserted in `test_gate_text_fits_the_hook_limit`).

## 7. Reproduce

```bash
# the offline suite (67 tests, no network):
python -m unittest discover -s tests

# fold status for a session:
fh-fold --session <session-dir> status

# the per-request table for a session:
python -c "
import json, pathlib
t = pathlib.Path.home() / '.freehand' / 'trace' / '<session-id>'
recs = [json.loads(l) for l in (t / 'requests.jsonl').read_text(encoding='utf-8').splitlines() if l.strip()]
resps = {r['n']: r for r in recs if r.get('kind') == 'response'}
for r in recs:
    if r.get('kind') == 'request':
        u = (resps.get(r['n']) or {}).get('usage') or {}
        cd = (u.get('input_tokens_details') or {}).get('cached_tokens') or 0
        print(r['n'], r['keep'], r['items'], u.get('input_tokens'), cd)
"
```

## 9. Runtime bridge on stock FreeHand 0.1.5 (0.5.0)

Setup: the five core files were restored to the stock 0.1.5 copies from `/tmp/fh-orig` (`session.py`, `hooks.py`,
`ui.py`, `control.py`, `runtime/agent.py`; `diff -q` clean). Only the add-on was installed.

- `fh-fold selftest` → PASS, `integration: runtime · FreeHand 0.1.5`: 14 checks ok, among them `resume keeps
  prompt.md frozen`, `capability diff delivered as a tail note`, `compaction threshold defers to Fold`.
- `fh-fold status` → `integration: runtime · FreeHand 0.1.5`; `status --json` has `integration.mode == "runtime"`,
  `patched == []`, `runtime == true`.
- Offline suite: 88 tests pass (`67` existing + `21` in `tests/test_corebridge.py`, including 2 against the real
  installed FreeHand: `test_registry_installs_wrappers_and_selftest_passes` and
  `test_end_to_end_resume_note_and_compaction_deferral`, which builds a real `Agent` on a temp session under
  `~/.freehand/sessions`, runs the real `hooks.attach` → `run_event("before_compaction")` → `hook.py` subprocess
  and gets `compaction_deferred` with the note in `transcript.json` and `compact_vetoes: 1` in `folds/state.json`).
- Live resume through `freehand.control.Controller` (copy of session `20261220-143119-6ce192` with a fake removed
  capability line in `prompt.md`), both orders:
  - app order (registry already built): `prompt_frozen: true`, 181 → 182 items (one `[harness] capabilities
    changed …` note), journal `capabilities_note`, `prompt_reloads: 0`, 3/3 wrappers installed, hook wired.
  - guard order (no pre-load; install happens inside stock `refresh_capabilities`): `prompt_frozen: true`, note
    delivered to the agent found on the stack, journal `capabilities_note`, `prompt_reloads: 0`, hook wired on
    that agent (`hook_wired: true`).
- Throwaway `freehand web --port 8793` on stock FreeHand: `GET /?token=…` → 200, `POST /api/workbench/fold` →
  `{ok: true, folds: 10, context: {used: 102063, window: 256000, pct_left: 60.1}, …}`, stderr empty.

Reproduce: `fh-fold selftest` (PASS), `python -m unittest discover -s tests` (88 tests).

## 10. Restore, undo, locked apply (0.6.0)

- Offline: `python -m unittest discover -s tests` → 112 tests OK (88 before + 24 `tests/test_restore.py`).
- Live CLI on a throwaway copy of session `20261220-143119-6ce192` (`test-rt-*` under `~/.freehand/sessions`, removed after):
  - `fh-fold restore B0013` on a 0.5.0 block → exit 1, "block B0013 has no raw copy (folds/B0013.json) … `fh-fold show B0013`", transcript untouched. `fh-fold undo` on the copy → exit 1 "nothing to undo".
  - `fh-fold apply` (new block B0014, 11 items, ~3.1K tokens) → `folds/B0014.json` written, state row `raw: folds/B0014.json`, transcript 82 → 72; `fh-fold status` shows `undo: fh-fold undo restores B0014`.
  - `fh-fold restore B0014` → 72 → 82 items, `restore exact: True` vs the pre-fold transcript.
  - apply again → `fh-fold undo` → "undid the last fold step — restored B0014: 11 raw items put back", `undo exact: True`.
  - `fh-fold merge B0012-B0013` → `M0002` (children digest blocks in `folds/M0002.json`); `fh-fold undo` → "restored M0002: 2 items", B0012 and B0013 back.
  - `folds/state.json` history tail: `[('fold','B0014'), ('restore','B0014'), ('fold','B0014'), ('restore','B0014')]`.
- The lock is per-session (`folds/.lock`); lock exclusion and concurrent apply are covered by tests (two threads, barrier, exactly one B0001 and one "transcript changed while folding" refusal).


## 11. Autonomy (0.7.0)

- Offline: `python -m unittest discover -s tests` → 135 tests OK (112 before + 13 `TestAttachment`/`TestProactive`/`TestGateHardening` in `tests/test_foldlib.py` + 5 in `tests/test_hook.py`).
- Incident that motivated the hook hardening: after an earlier patch mangled a literal in `foldlib.py`, `hook.py` crashed on import and the pre_bash hook failed closed for EVERY command including `fh-fold`; recovery needed a manual PowerShell repair. Now `tests/test_hook.py::test_broken_foldlib_fails_open` locks in exit 0 for that case, and `test_pre_bash_fails_open_without_fh_fold` / `test_compaction_fails_open_without_fh_fold` for a missing `fh-fold`.
- Live: `fh-fold status` on session `20261220-143119-6ce192` (integration runtime, FreeHand 0.1.5), `fh-fold selftest` PASS.

## 12. Recall, verify and alarms (0.8.0)

- Offline: `python -m unittest discover -s tests` → 161 tests OK (135 before + 23 in `tests/test_recall.py` (`TestFind`, `TestVerify`, `TestAlarms`, `TestCli`) + 3 in `tests/test_foldweb.py::TestPanelRecall`).
- `find`: an archive hit reports the archive's own `NNNNNN|` line number, `--regex` / `--case-sensitive`, context lines, limit and truncated flag, digest hits after archives, empty or invalid pattern is a `FoldError` (CLI rc 1); text output shortens lines over 240 chars and ends with the `sed -n` / `fh-fold show` footer.
- `verify`: a fresh fold is OK and restorable; missing archive → problem; missing fold raw → warning and `restorable no`; corrupt raw → problem; merge without raw → problem; `block=` filter and unknown block; orphan files → warnings; `block_health` ignores a missing fold raw but flags a missing merge raw; CLI verify rc 0 / rc 1.
- Alarms: gate refusal, TTL bypass, cap bypass, nudge and compaction defer each append one row with the expected kind; the list is capped at 100; `alarms_summary` counts; `status_data` / `status_text` carry alarms and a health line only when unhealthy.
- Panel: `history` is chronological (fold and merge rows, baseline hit carried from `fold_stats`) and capped at 20; `alarms` total / by_kind / last; `health`; an old state without alarms still panels.
- Live on session `20261220-143119-6ce192`: `fh-fold find "gate_since" --context 1 --limit 2` returned truncated hits in `folds/B0016.md` with item bars, context and the footer; `fh-fold verify` → OK, 7 blocks (M0002, B0015–B0020), all archive/raw/restorable yes, no warnings; the `/api/workbench/fold` payload carried 20 history rows ending with B0020 (hit 65.6, recovered in 1 call), one `gate` alarm and `health ok`.

## 13. Release candidate 0.9.0: id reuse fix, soak, CI, install from URL

- Offline: `python -m unittest discover -s tests` → 165 tests OK (161 before + 4 in `tests/test_soak.py`: `TestIdReuse` ×3, `TestSoakTool` ×1).
- Soak tool found the id-reuse defect on its first long run: seed 20261220, cycle 75, after `fold B0001 → restore B0001 → fold B0001` (same id reused, `folds/B0001.md` and `.json` overwritten) 362 of the markers written so far were gone from the transcript, the archives and the raw copies. After the `used_ids()` fix the same seed runs 150 cycles clean (878 markers, 54 folds, 8 merges, 37 restores, 20 undos, 30 verifies, all restored at the end); six more seeds (1, 2, 3, 7, 99, 424242) at 60 cycles each run clean as well.
- Default soak run (seed 20261220, 60 cycles, 3.4 s): 585 items at the end, 401 markers all back in the transcript after `restore_all`, 395 markers seen in an archive, folds 23, merges 5, restores 10, undos 10, verifies 12, `find` probes 12, `verify` ok with no warnings every time, panel payload ok every time.
- `tests/test_soak.py`: fold after restore gets B0002 and the B0001 archive and raw copy stay byte-identical and `find` still reaches them; merge after undo gets M0002 with the M0001 archive untouched; `used_ids`, `next_fold_id` and `status.next_block`; the soak tool returns 0 through `main(["--cycles", "12", "--seed", "5"])`.
- CI: `.github/workflows/ci.yml` (3 OS × 4 Python versions: unit suite + 40-cycle soak). First run on `main` (run 50669393063, commit 2430619): 12/12 jobs green in 1m8s (ubuntu 5–14 s, windows 16 s–1m3s, macos 9–33 s); the only annotation was GitHub's Node 20 deprecation notice for `actions/checkout@v4` / `actions/setup-python@v5`, so the workflow now uses `checkout@v5` / `setup-python@v6`. The two live-bridge tests skip on the runners (`freehand` not importable); everything else runs there: 163 of 165 tests plus the 40-cycle soak. After bumping the actions, run 50669571952 on commit 36ad8ac was green again (12/12 jobs, no annotations).
- Install from URL: `FREEHAND_HOME=<temp dir> freehand addons install https://github.com/santera-pixel/context-fold` → `installed context-fold 0.9.0`; `freehand addons list` shows `context-fold 0.9.0 [enabled]`; `freehand addons doctor context-fold` → `ok`; `fh-fold selftest` run from the clone → all 14 checks `ok` (integration: runtime · FreeHand 0.1.5); `git log` in the clone is commit 2430619. `freehand addons update context-fold` → `context-fold: Already up to date.` (the first attempt timed out with `Failed to connect to github.com:443` after ~21 s — the GitHub connection from this machine is intermittent; the initial push and `gh repo create --push` needed a retry for the same reason); the update path is FreeHand's own git update in the existing clone, not add-on code.

## 14. Recall facts, panel state, real-session soak (0.9.1)

- Offline: `python -m unittest discover -s tests` → 177 tests OK (165 before + 4 in `tests/test_recall.py::TestFacts` + 3 in `tests/test_foldlib.py::TestChecklist` + 4 in `tests/test_foldweb.py::TestPanelState` + 1 in `tests/test_soak.py::TestSoakCopy`). `node --check web/fold-panel.js` passes.
- Facts: `_split_block_content` cuts a block at `INDEX_HEAD`; `index_fact_checks` reads requests, paths (a forward-slash drive path `C:/proj/quokka_store.py` now found too — `_PATH_RE` fixed) and reported errors out of the fold index. A digest that names them verifies with no warning and `verify_text` shows `facts 3/3`; a generic digest gets the warning `digest does not mention N of M index fact(s): …` and no problem; a merge block reports `facts 0/0`.
- Checklist: with a fold due on a request that names `quokka_store.py` and a `RuntimeError`, the nudge contains the request, the path and the error and stays ≤ 2000 chars; gate and compaction reasons contain `Keep in the digest:` and stay ≤ 1000 chars (`test_gate_text_fits_the_hook_limit`); nothing is added when no fold is due.
- Live on session `20261220-143119-6ce192`: `fh-fold verify` → OK, 7 blocks (M0003, B0021–B0026), no problems, fact warnings on the six folded blocks written before 0.9.1 (B0021 11/21, B0022 7/17, B0023 10/22, B0024 9/21, B0025 10/15, B0026 10/11; M0003 0/0). Panel payload: ok, 26 folds, 3 merges, 20 history rows, 7 alarms, `cache {state: warm, hit: 97.5, calls: 983}`, `savings {folded_tokens: 427826, stack_tokens: 15973, saved_tokens: 411853, saved_pct: 96.3, compaction_est_tokens: 42783, vs_compaction_tokens: 26810}`, `health ok`.
- Panel state tests: cache warm (≥ 80 %), cool (≥ 30 %), cold, and none before any call; savings count only blocks still in the stack (merge blocks through `state["merges"].merged`): folded 50000, compaction estimate 5000, `vs_compaction` = 5000 − stack, zeros when no blocks; four recovery calls raise exactly one `slow_recovery` alarm and set `recovery_alarmed` (a second panel call does not repeat it), one-call recovery raises none.
- Real-session soak: `python tools/soak.py --copy-of C:/Users/Santera/.freehand/sessions/20261220-143119-6ce192` → SOAK OK in 26.5 s: 7 blocks copied (M0003, B0021–B0026), real restore of M0003 from `folds/M0003.json` ok, folds 20, merges 13, restores 18, undos 7, verifies 12, `find` probes 12, 352 of 352 markers back in the transcript at the end. Synthetic default run (seed 20261220, 60 cycles): SOAK OK, 401 of 401 markers, folds 23, merges 5, restores 10, undos 10. `tests/test_soak.py::TestSoakCopy` runs copy mode on a synthetic folded session (`real restore ok`, `SOAK OK`).
- CI: run 50671531594 on `main` (commit 158d85b) and run 50671534534 on tag `v0.9.1`: 12/12 jobs green on ubuntu/windows/macos × Python 3.10–3.13 (unit suite + 40-cycle soak).

## 15. 1.0.0 release (2026-12-20)

All six [1.0.0 criteria](../README.md#100-criteria) held at tag `v1.0.0`. The code is the 0.9.1 tree unchanged.

- Nothing lost: `python tools/soak.py` (seed 20261220, 60 cycles) → SOAK OK, 401 of 401 markers back, folds 23, merges 5, restores 10, undos 10, verifies 12; the `--copy-of` real-session soak and the 177-test suite recorded in section 14 are unchanged by the release commit (`Ran 177 tests … OK` on the 1.0.0 tree).
- Reversible and ids never used twice: `test_soak.py` and `test_restore.py` (sections 12–13) pass on the 1.0.0 tree; the copy soak's byte-for-byte real restore of M0003 is unchanged.
- Recall: `fh-fold verify` on session `20261220-143119-6ce192` → no problems on any block; fact warnings only (`facts 11/21`, `12/20` on the newest blocks).
- Visible: the Fold panel payload recorded in section 14 (`cache {warm, hit 97.5, calls 983}`, `savings {folded_tokens 427826, stack_tokens 15973, saved_pct 96.3}`, alarms, history, health) is what the 1.0.0 panel serves.
- Bounded and documented: README `## 1.0.0 criteria`, Known limits (shape-only classification, fact coverage is a warning), DESIGN, this file and CHANGELOG `[1.0.0]` are part of the tagged tree.
- Shipping: `addon.json` version `1.0.0`; install from the GitHub URL in a clean `FREEHAND_HOME` → `installed context-fold 1.0.0`, `freehand addons list` shows `context-fold 1.0.0 [enabled]`, `freehand addons doctor context-fold` → `context-fold: ok`, `freehand addons update context-fold` → `context-fold: Already up to date.`; `fh-fold selftest` → 14 checks `ok` (integration: runtime · FreeHand 0.1.5). CI run 50673670630 on the release commit `b69d39f` (tag `v1.0.0`): 12/12 jobs green on ubuntu/windows/macos × Python 3.10–3.13. This section was committed after that run and the tag moved forward to this commit; CI run 50673860950 on the tag commit `47d36ab` (this section): 12/12 jobs green.

## 16. Session titles after a fold (1.0.1)

- Unit: `tests/test_foldlib.py::TestSessionTitle` (3 tests): a fold stores the real first message in `session.json`
  as `title` (clipped to 80 chars at a word, matching FreeHand's `clip_title`) while the transcript's first user
  item is now the fold block; an existing title is not overwritten; no `messages.json` -> no title invented.
- Suite: `python -m unittest discover -s tests` -> `Ran 180 tests ... OK`.
- Live: on this machine five sessions in the `New folder` project whose transcript starts with a fold block had no
  `title` and displayed the fold header (`20261220-143119-6ce192` -> `[fold block M0004] merged 7 blocks ...`,
  `162705-13f034`, `172409-e75de0`, `182546-7c6f7e`, `test-restore-5645`); `ensure_session_title()` repaired all
  five to their real first lines (e.g. `yo, since commandcode plan ran out i switched to openrouter ...`,
  `say, deepseek v4.1 1214 have the ability to do parallel tool calling ...`), matching what `messages.json`
  records.
