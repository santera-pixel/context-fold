# Context Fold — design notes

## The constraint everything follows from

FreeHand sends the whole transcript on every request: `frame = {model, messages, tools, stream, …}` where `messages`
is `[system] + transcript items`. The transcript is append-only (`keep + add`), so each request repeats the previous
one token for token and the provider's prompt cache bills the shared prefix at the cached rate. Measured on the live
session: 212 of 220 requests were pure appends, and steady-state hit rate was 98–99% once the preset pinned one
provider.

Any compression scheme that rewrites the head of that message list destroys the shared prefix. That is exactly what
FreeHand's built-in compaction does today: one summarizer call, then the whole transcript is replaced by the summary,
and the next request re-reads everything at full price (measured in the live session: 24,000 input tokens, 384 cached,
1.6%). The summary is also the only copy — the raw turns are gone from the prompt.

Context Fold is the other trade: **compress the tail of the finished context, never the head.**

## Shape

```
[ system + tools ]  [ B0001 digest ]  [ B0002 digest ]  [ current exchange (raw) ]
    never touched        never rewritten after creation    everything after the last real request
```

- **Frozen head**: messages 0..k (system, tools, and every block already in the stack) are kept byte-identical. Any
  request after a fold is a prefix extension of the fold request, so the cache hits from the first token to the end
  of the last block.
- **Fold boundary**: the *last real user request* — not a token count. Everything before it is finished work; it
  becomes one digest block. Everything from it on is the live exchange and stays raw until the next request
  arrives. This makes the residue deterministic and small: at the moment a fold is applied it is just the digest
  plus the request and whatever the turn has done so far.
- **Blocks are user-role messages** starting with `[fold block B0001]`, carrying a metadata header (what was folded,
  estimated tokens, timestamp, archive path) and the digest body. They read as a briefing from the user's side and
  never look like something the model said itself.
- **Archive**: every folded item rendered as line-numbered plain text, `000123| ` prefix, one bar per item
  (`════════ item 7 · assistant ════════`), reasoning shown as `[reasoning]`, tool calls as their name and arguments.
  It is written before the transcript and never modified. `grep -n` / `sed -n` over the ordinary bash tool is the
  retrieval interface — no new tool is needed.
- **In-band digesting**: no extra summarizer call. The directive tells the model to write the digest itself and pass
  it to `fh-fold apply` in its next tool call. The main model is already holding the whole context (cached), so this
  costs only the digest's output tokens; a separate summarizer call would pay a fresh request and sit on the
  critical path for seconds. A/B: in-band digest kept 15/15 planted facts; the old summarizer kept 14/15.

## Getting the model to act: directive position

The directive has to be where the model actually reads. Probes against the live endpoint (`docs/VERIFICATION.md`):

| Placement | Result |
|---|---|
| user-role notice buried at item 16 of 20 | ignored in 5 of 5 wordings |
| same notice rewritten as system-role message | ignored |
| system rule added to the existing system prompt | ignored |
| **notice as the last message of the conversation** | **followed** |
| **notice just before the new user request / just after it** | **followed** |
| **blocked-tool-result refusal (`bash: blocked by hook: …`)** | **followed** |

So there are two delivery channels, both ending up at the edge of the conversation:

1. `post_turn` / `on_session_start` — append the `[fold] REQUIRED NOW …` notice to the end of the transcript; it is
   the last thing the model sees before its next request.
2. `pre_bash` — when a fold is due and the model calls bash, refuse the command (non-zero exit, directive on
   stderr; FreeHand turns that into `bash: blocked by hook: <text>` as the tool result) with the exact
   `fh-fold apply <<'FOLDDIGEST' … FOLDDIGEST` command to run instead.

Directives must be short: the harness caps a hook's refusal reason at 1,000 characters, so `gate_text` is ~550.

## Two tiers

- **Tier 1 — fold**: finished raw turns → one digest block. Triggered when the foldable raw span exceeds
  `budget_tokens` (default 12,000 estimated tokens).
- **Tier 2 — merge**: adjacent blocks → one digest block (`fh-fold merge B0001-B0002` → `M0001`), triggered when the
  digest stack exceeds `merge_hint_tokens` (default 16,000). Merging is the only operation that rewrites the head,
  so it is deliberately rare: with 1.2–1.5K-token digests the stack needs ~10 blocks before the first merge.
  The gate (fold or merge) prefers a fold when both are due; the merge follows on the next bash call.

## Ids and bookkeeping

- Block ids `B0001…` are derived from the ids present in the transcript (`max + 1`), so no separate counter can
  drift. Merge ids `M0001…` likewise.
- Per-session state lives in `<session>/folds/state.json`: every fold and merge with its stats, notice and gate
  counters, the last notice's span size (growth gate), the merge-notice marker, the gate streak (safety valve).
- Settings: `DEFAULTS` ← `$FOLD_CONFIG` ← add-on `config.json` ← `<session>/folds/config.json`.
- `fh-fold disable` touches `<session>/folds/DISABLED`; every hook checks it first.

## What was considered and not used

- **billion-context-style digest with a 50K raw zone**: the raw zone never shrinks, so the context floor is 50K; and
  its summaries come from a separate call on the critical path. Fold's boundary is the exchange, so the floor is one
  exchange.
- **Serving-side visibility masking (Portal)**: ~98% hit rate with the full context still in the prompt, but it needs
  control of the inference server (SGLang). Not reachable through OpenRouter.
- **FreeHand compaction as the mechanism**: rewrites the head; measured 1.6% cache on the next call and destroys the
  raw turns. (Compaction stays useful as an overflow fallback when folding cannot run.)
- **A new retrieval tool for the archive**: the bash tool with `grep`/`sed` is already there; a new tool would add a
  schema to every request and change the tool block — which is part of the cached prefix.

## Interplay with FreeHand

- **Transcript edits**: the hooks write `<session>/transcript.json` with the same JSON shape the harness uses
  (`{"items": [...]}`). FreeHand's `load_transcript_if_edited` adopts the edit before its next request (journal:
  `transcript_edit`, with item counts) and keeps the in-flight turn appended after the edited list. This is the
  same channel the model itself is told it may use.
- **Frozen system prompt**: FreeHand 0.1.5 used to re-read `prompt.md` and rewrite its `<capabilities>` block on
  session resume when the capability list changed (`refresh_capabilities`), breaking the prefix at token 0 for one
  request (measured: 24,000 in, 384 cached). `patches/freehand-0.1.5-context-fold.patch` replaces that with
  `session.capability_update()`: `prompt.md` is never written; the added/removed capability lines are appended to
  the conversation as a `[harness]` note (`capabilities_note`), the same channel as any other tail change.
- **Compaction handover**: the same patch adds a `before_compaction` hook event. `compact_context()` asks it
  (blocking) before compacting; a non-zero exit with text on stderr appends that text as a note, journals
  `compaction_deferred` and skips compaction for that request. `compact_veto_max` bounds the veto: after that many
  vetoes without a fold, compaction runs. `force=True` (overflow) never asks the hook. The hook text is the same
  directive the pre_bash gate uses, so the model's next move is one `fh-fold apply` heredoc.
- **Telemetry** (`foldweb.py`): read-only, computed from artefacts the harness already writes — `folds/state.json`
  (block, `at`, items, tokens, digest chars) and `log/journal.jsonl` `model_call` rows (`ts`, `turn`,
  `input_tokens`, `cached_tokens`, `cost_usd`). A fold's call is the first call with `ts >= at`. Its baseline is
  the median of the 5 calls before it. **Recovery** is measured by *tail overhead*: `overhead(k) = input(k−1) −
  cached(k)`, which is ~130 tokens in a steady session because the harness rewrites its turn note after every
  call. A bare hit percentage misleads once the context shrinks (12K context with 130-token tail and 500 new
  tokens reads 86% forever), so recovery = first call where `overhead <= max(3×base_tail, base_tail+300, 150)` or
  the hit is within 2 points of the baseline, not counting the call of a later fold.
- **Tool definitions** are part of the prefix too; the capability line only adds text to the prompt once at session
  start.

## The Fold panel and the shared rail (0.4.1)

`foldweb.py` turns the journal's `model_call` rows and `folds/state.json` into the panel payload; `web/fold-panel.js`
draws it. The chip does not sit in FreeHand's hint line. The script creates a shared rail (`#fh-rail`) and inserts it
directly after `#composer` (`composer.insertAdjacentElement("afterend", ...)`), re-asserting the position whenever
`#dock`'s children change. Context Fold's chip takes the left end (`margin-right: auto`); the OpenRouter and Command
Code meter chips (add-ons `openrouter-meter` / `command-code-meter` 1.1.0) take the right end. The rail has a fixed
min-height (30 px) so nothing below it moves when chips appear or disappear, and `[hidden]` children are removed from
layout explicitly (`#fh-rail > [hidden] { display: none !important }`) because the panel's own `display: flex` would
otherwise beat the user-agent `[hidden]` rule. Session changes are followed through `freehand-session` and
`freehand-state` (the app's *New conversation* fires only the latter), so the chip clears instead of showing the
previous conversation.

## Robustness and agent awareness (0.4)

- **The cut stays at the last user request.** FreeHand adopts an edited transcript between calls and re-appends the
  in-flight turn's items after it. A fold that summarized part of the current exchange would therefore be undone or
  duplicated, so the foldable span is always the finished turns before the last real request — never the exchange.
  A long bash-less turn grows the kept exchange until the next user request; `fh-fold status` shows its size and
  the fold then takes all of it in one block.
- **Deterministic fold index.** The digest is the model's prose and its quality varies. `index_facts()` extracts by
  rule what an agent needs from a folded span and `render_index()` appends it under the digest inside the block:
  user requests verbatim (first 180 chars, up to 12), tool call counts, bash commands (first line, repeats counted),
  paths mentioned (URLs excluded), and the error line (last matching line, e.g. `KeyError: 'rows'`) of every tool
  result that reported one. It is short,
  bounded, and costs nothing at fold time; it is what makes a digest that forgot something still recoverable
  without a grep. A merge index lists each merged block's header (span, tokens, date, archive) for provenance.
- **Heredoc guard.** The directive puts the digest inside `<<'FOLDDIGEST'`. A digest line that is exactly
  `FOLDDIGEST` or `FOLDMERGE` would end the heredoc early and let the rest run as shell commands, so
  `check_digest()` refuses such a digest with a message the model can act on (the archive is not written, the
  transcript is unchanged). The markers inside prose are fine.
- **Telemetry where the agent looks.** `fh-fold status` prints the last fold's cache line (fold call hit vs
  baseline, extra miss/cost, calls to recover) and the context window, from the same `foldweb.py` numbers the panel
  draws; `status_data()` exposes the same under `telemetry`. A status that cannot import `foldweb` still works.
- **What was deliberately not added.** Mid-exchange folding (see the first point), self-healing of a lost
  transcript edit (the raw items are still there, so the gate simply fires again and the model folds again), and
  per-item truncation of oversized tool results (the exchange is in flight; editing it is the same hazard).

## The runtime bridge: zero core edits (0.5.0)

Through 0.4.x the frozen prompt head and the compaction veto needed three edits in `site-packages/freehand`
(`session.capability_update`, `hooks.EVENTS` + `hooks.attach`, `Agent.compact_context`). Those edits are a
liability: a FreeHand upgrade overwrites them, a fresh install does not have them, and the add-on's value depends on
a file the person has to patch by hand.

FreeHand already loads add-on code in-process: `Registry._load` execs `addon.py` and calls `register(api)` the first
time capabilities are built — and the `freehand` CLI builds its parser (`addons.add_cli(sub)`) at start-up of every
command, before any session exists. `addon.py::register` therefore calls `corebridge.install()`, which replaces
three module-level objects in the running process:

| Stock object | Wrapper | What changes |
|---|---|---|
| `hooks.attach(agent, session_dir, cwd)` | calls the original, then sets `agent.before_compaction_hook` | the `before_compaction` event exists on stock 0.1.5 |
| `Agent.compact_context(self, *, force)` | pre-checks threshold via `runtime.compaction.settings/context_tokens/threshold`; asks the hook; a note → `append_note`, `save_transcript`, journal `compaction_deferred`, return False | compaction is deferred to Fold exactly as the patched version did; `force=True` and a silent hook delegate to the original |
| `session.refresh_capabilities(d, cwd, project=True)` | computes the added/removed `- ` capability lines, appends them as a `[harness]` note to the remembered agent (or the transcript), returns False | `prompt.md` is never rewritten; the caller does not reload the prompt |

Why this is safe:

- **Signatures are checked before wrapping.** If a stock function is missing or its parameter names differ, that
  wrapper is skipped (`install()` records it in `state()["errors"]`) and the original keeps running. A wrapper's
  own body is guarded too: an unexpected exception in the pre-check falls through to the original method; a failing
  capability diff returns False (the prompt stays frozen and nothing is delivered) rather than rewriting the prompt.
- **Hook text is filtered.** `run_event(..., blocking=True)` returns any non-zero hook's stderr as the reason; only
  text that looks like a note (`[harness]`, `[fold]` or the deferral prefix) vetoes compaction, so a timed-out or
  crashing hook cannot replace a directive with a traceback.
- **The agent is remembered weakly.** `hooks.attach` stores the agent in a `WeakValueDictionary` keyed by the
  resolved session dir; `refresh_capabilities` looks it up. No agent → the note goes to `transcript.json` as a user
  item, the channel the fold notices already use.
- **The in-flight write guard** covers the one path where the add-on loads *inside* the stock
  `refresh_capabilities` call (a process that imports `freehand.control` / `freehand.ui` directly instead of going
  through the CLI): the call frame is already past the wrapper and would write `prompt.md` at its end. `install()`
  walks the stack, captures `(d, cwd, project)` and the agent, and wraps `pathlib.Path.write_bytes` for 3 seconds:
  a `prompt.md` write to that session dir is suppressed (the note is delivered, the hook wired) and the function
  returns `len(data)` so the caller's "changed → reload" path reloads the same, unchanged prompt from disk.
- **Idempotent** across `addons.reload()`: already-wrapped functions report as installed.

`integration_static()` (a file read, no import) classifies the install for `fh-fold status`: `runtime` (stock +
bridge), `patched-file` (all three edits present), `mixed`, `none`. `fh-fold selftest` is the live check: wrappers
marked on the real modules, manifest hook events, `fh-fold` on PATH, a temp-session capability diff that leaves
`prompt.md` byte-identical and lands as a tail note, and a stub agent over the threshold that is deferred with a
note and a journal row.

## Restore, undo and the locked apply (0.6.0)

A fold was one-way until 0.6.0: the archive kept every word, but nothing put the raw items back into the transcript. The shape now is a **raw sidecar** per block: `folds/<BID>.json` (`{"version":1,"kind":"fold","block","at","items":[...]}`) written by `write_raw_fold`, and for a merge `folds/<MID>.json` (`{"version":1,"kind":"merge","block","at","ids":[...],"blocks":[...]}`) written by `write_raw_merge`. The `.md` archive stays the greppable line-numbered copy for people and `fh-fold show`.

`restore_block(session_dir, bid)` expands the block in place with its raw parts and runs `verify_items` on the result before writing anything. A block can be restored even when a later merge swallowed it: `_restore_plan` finds a present merge whose raw copy directly or transitively (`_contains`, bounded by a seen-set) holds `bid`, expands that merge first (repeat for nested merges), then expands `bid`. Restoring a merge puts the merged *blocks* back, not raw items — the raw of each block is the next step if wanted. `undo_last` takes `undo_candidate`: the last `history` row with `op` in fold/merge whose block is still present and has a raw copy, falling back to the last present block with a raw copy (so a lost state row after a crash still undoes). Pre-0.6 blocks have no sidecar: restore refuses with a message pointing at the archive and `fh-fold show`, never a partial write.

**Atomicity.** `session_lock(session_dir, timeout=15)` takes `folds/.lock` (byte 0, `msvcrt.locking(LK_NBLCK)` on Windows, `fcntl.flock(LOCK_EX|LOCK_NB)` elsewhere), polling every 50 ms; timeout raises `FoldError` saying nothing was written. `apply_fold` and `merge_blocks` now load the transcript before the lock, then under the lock re-read it and refuse if it differs (`the transcript changed while folding/merging`) — a concurrent fold or an app-side append cannot be overwritten. Inside the lock the order is raw copy → archive → transcript → state, each through `atomic_write_text` (temp in the same dir + `os.replace`). A kill after the transcript write but before `save_state` leaves a valid folded transcript without a state row; `undo_candidate`'s fallback recovers it (tested). History rows `{"op":"fold"|"merge"|"restore","block","at",...}` in `folds/state.json` make the sequence auditable and drive `fh-fold status`'s `can_undo`.

Tests (`tests/test_restore.py`, 24): exact round trip, raw shape, dry-run, unknown block, missing/corrupt raw, merge restore, restore inside merge, nested merges, undo chains through merge and folds, stale/empty history fallback, changed-transcript refusal, crash before/after transcript write for fold and restore, lock exclusion (a thread holding the lock blocks a second acquire), restore taking the lock, concurrent apply (one wins), status `can_undo`.


## Autonomy (0.7.0)

**Attachments vs requests.** `freehand see` appends one user item: `{"role":"user","content":[{"type":"text","text":"a.png; b.png"}, {"type":"input_image",...}]}` — the text part is only the bare file names, joined by `"; "` and cut at 400 chars. `is_attachment(item)` accepts that exact shape (`IMAGE_PART_TYPES`, `_image_parts`, `_label_text`, `_is_image_label` accepting a truncated final segment only at exactly 400 chars); `is_request` excludes it, so the fold cut stays on the last real request and a trailing screenshot remains in the kept raw tail, while an attachment before the cut is simply foldable. Prose next to an image is still a request.

**Proactive fold.** `context_usage(items, an, cfg, session_dir)` returns `(used, window)`: `used` is the numbers in the newest `[harness] … context X / Y tokens` note as long as no fold block sits after it (the note counts system prompt + tools, so it beats our estimate); otherwise `an.total_tokens`. `window` is `cfg context_window`, else the session `config.json` value, else the note's Y. `fold_due(an, cfg, used, window)` returns a human reason string or None: over `budget_tokens` → "over the fold budget (X)"; else (foldable ≥ `min_fold_tokens`) `used ≥ window*proactive_pct/100` → "over the proactive limit: the context is N% full (X of Y tokens)"; or `foldable ≥ min(budget, window*proactive_cap_pct/100)` → "over the proactive fold cap (X of a Y token window)". `fold_due_for` wraps it. `fold_due` drives `maybe_nudge`, `gate_decision`, `compaction_decision` and `status_data`; the reason is interpolated into `nudge_text`, `gate_text`, `compaction_text` ("that are {why} and must be folded"). `_merge_hint` now uses `_merge_spec(ids[:-1])` (the old `{ids[0]}-{ids[-2]}` produced invalid specs like `M0001-B0014`).

**Gate hardening.** `gate_decision`: `FH_FOLD_GATE` in 0/off/false/no → None; `is_fold_command(command, cfg)` now also passes any `cfg["gate_allow"]` regex via `re.search` (invalid regex ignored); the size precheck uses `min(budget, merge_at, min_fold_tokens)` so small-but-proactive sessions are parsed; state `gate_since` is set at the first refusal of a streak and, when older than `gate_ttl_s` (via `_age_seconds`), the next command is let through once (`gate_bypass += 1`, streak reset, `gate_since = None`, gate re-arms); the `gate_max_blocks` safety valve now also resets the streak so the gate re-arms after one bypass; `apply_fold` / `merge_blocks` clear `gate_since`. `hook.py` imports foldlib inside a `try` (`fl = None` → exit 0) and checks `_fh_fold_available()` (FH_FOLD_BIN exists, or `shutil.which("fh-fold")`, or the standard shim path) before `pre_bash` and `before_compaction`, exiting 0 when absent — the earlier failure mode where a syntax error in foldlib made the pre_bash hook fail closed for every command (including `fh-fold`) is now fail-open.

## Recall, verify and alarms (0.8.0)

**Find.** Archives are the only place the raw folded text survives, so recall starts there: `find_in_session` reads every `folds/*.md` line by line, strips the `NNNNNN| ` prefix, tracks the `════════ item N · label ════════` bars so a hit can name its item, optionally attaches ±`context` lines, then searches the block digests (`item_text` of each `is_block` item) for text that only lives in the digest. Hit line numbers are the archive's own, so the printed `sed -n '<line>p' <session>/folds/<BLOCK>.md` works as-is. Text output shortens any line over 240 chars (`_short`) because archived tool arguments are often one huge JSON line; `--json` returns the full text.

**Verify.** `verify_session` is a read-only audit of the visible stack: for each block in `transcript.json` it checks digest, archive, raw sidecar, restorability via `verify_items`, and the state entry; merge raw must carry its ids/blocks. Missing raw for a B block is only a warning (pre-0.6.0 folds had none) while a missing merge raw is a problem, because the nested blocks' text would be lost. Files under `folds/` that belong to no visible block and no state entry are warnings. `block_health` is the cheap existence-only variant the panel polls (archive non-empty, merge raw present).

**Alarms.** Instead of a separate log, gate, nudge and compaction decisions append a small `{at, kind, detail}` row to `state["alarms"]` (`_alarm`, capped at `ALARMS_MAX = 100`) at the moment they update the counters: `gate`, `gate_bypass` (TTL or cap), `nudge` / `merge_nudge`, `compact_defer`. One source of truth for `status`, the panel and tests; `alarms_summary` gives total, counts by kind, recent rows and the last one.

**Panel history.** `foldweb.panel` reuses `fold_stats` for each fold row (same hit and recovery numbers as the last-fold cards) and adds one compact row per merge from `state["merges"]`; the payload keeps the last `HISTORY_ROWS = 20` rows chronological and the popover shows 8 newest first. `health` drives an alarm box and an amber chip class; `alarms` shows the counts and the last event.

## Release, CI and the soak (0.9.0)

**Ids are never reused.** `Analysis.next_num` only sees the blocks that are visible in the transcript, which was enough while folds were append-only. Once `restore` and `undo` could take the newest block out again, the next fold computed the same id (B0001 again) and `apply_fold` wrote `folds/B0001.md` and `folds/B0001.json` over the earlier ones: the restored text came back but the archive of the fold that produced it was gone. The soak test found this in its first long run (362 markers lost at cycle 75). `used_ids(session_dir, items)` now takes the maximum B and M number over the visible blocks, `state["folds"]`, `state["merges"]` (including their `merged` ids) and `state["history"]`; `next_fold_id` and `next_merge_id` allocate above it, and the notices and `status.next_block` suggest the same id. State is the durable record and restore/undo never remove entries from `folds`/`merges`, so a used id is always known. Files under `folds/` are deliberately not scanned: a fold that crashed after writing the raw copy and archive but before the transcript write leaves an orphan pair, and the retry should take the same id and overwrite that pair instead of leaking orphans. (A fold that crashed after the transcript write is visible in the transcript, so the retry moves to the next id.)

**The soak as an oracle.** `tools/soak.py` does not judge digest quality; it checks the lifecycle. A seeded RNG builds a synthetic session out of exchanges shaped like real ones (request, tool rounds with JSON arguments and unicode, harness note, reply), then applies random operations with weights (fold 5, merge 3, restore 4, undo 2) and keeps the invariants that must hold whatever the sequence: every marker ever written is still in the transcript, an archive or a raw copy; each fold replaces exactly the pre-cut blocks plus the raw span and its raw copy holds exactly the folded items; each merge names a run of adjacent blocks whose raw blocks equal the merged items; restore and undo equal the raw splice of the transcript; `verify` is ok without warnings and `block_health` ok; `status` and the panel payload build; `find` finds markers that live only in an archive; and at the end, after restoring every block, all blocks are gone and every marker is back in the transcript. Random sequences reach states hand-written tests do not: merge inside a merge that is then restored through an unwrap, a restore of a block the undo candidate would pick, repeated folds after restores, ids colliding with merge ids. It is deterministic per seed and fast enough for CI (60 cycles about 3 s; a 400-cycle run takes about a minute). The trade-off is that it cannot see a digest that is wrong in content, only one that is lost or misplaced.

**CI and distribution.** `.github/workflows/ci.yml` runs the same two commands a developer runs locally (`python -m unittest discover -s tests -v`, `python tools/soak.py --cycles 40 --seed 20261220`) on Ubuntu, Windows and macOS across Python 3.10–3.13, with no dependencies to install. The add-on stays a folder of stdlib Python plus a `addon.json` at the repository root, which is exactly what `freehand addons install <git url>` expects: it shallow-clones the repository into the add-ons root and the launcher is written by the add-on system, so there is no packaging step to drift from the source.

## Recall facts, panel state and real-session soak (0.9.1)

**Digest facts are checked against the index, not a model.** 0.8.0's verify could tell that an archive and raw copy exist; it could not see whether the digest itself kept the concrete things that were folded away. The fold index already lists them in a regular shape, so `verify_session` splits the block at `INDEX_HEAD` (`_split_block_content`), parses the index back into facts (`index_fact_checks`: requests from the `· item N: “text”` lines under `user requests in this span`, skipping the "more requests are in the archive" line; paths from `paths mentioned: …`; errors from the `tool results reporting errors:` bullets) and asks whether any distinctive word of each fact (or the path, or its basename) occurs in the digest (`check_index_facts`, `_fact_needles`: words of 5+ characters that are not stop words, falling back to 3+). A missing fact is a warning, never a problem: a digest is prose written by the model, and the check is a reminder, not a contract. Merged blocks are digests of digests and index no facts, so they have nothing to check. `_PATH_RE` had to accept `C:/proj/x.py` as well as the same path with backslashes; before that fix the index listed no paths for forward-slash drive paths, which is how most of the harness's own paths are written.

**The checklist moves the check earlier.** A warning after the fold is cheap but late, so the same facts are computed from the transcript before the fold (`fold_checklist`: up to 3 bullets — the pending requests shortened to 120 characters, up to 5 paths, 2 commands, 2 errors) and inserted into the `[fold]` notice. The gate refusal and the compaction note carry the one-line form (`fold_fact_line`, `Keep in the digest: …`) because the hook truncates a reason at 1000 characters; the test `test_gate_text_fits_the_hook_limit` holds that line, and the compaction note uses the one-liner because the multi-line checklist pushed it to 1154 characters. `test_foldlib.TestChecklist` asserts the directive names the request, the path and the error of a folded exchange; `test_recall.TestFacts` asserts a digest that names them has no warning and a generic one has the warning.

**Panel: cache state and savings.** The payload already had the per-fold cache numbers; the panel adds two derived views. `cache.state` is the hit rate of the last model call recorded for the session: `warm` at 80 % (`WARM_HIT`) or more, `cool` at 30 % (`COOL_HIT`) or more, else `cold`, and `None` before any call. `savings` compares the two strategies on the blocks still in the transcript: `folded_tokens` is the token estimate of the text those blocks replaced (from `state["folds"]`, resolved through `state["merges"]` for merge blocks), `stack_tokens` is what their digests cost now, and `compaction_est_tokens` is `folded_tokens` × `COMPACTION_KEEP_PCT` / 100 (10 %), presented as an estimate, not a measurement: compaction keeps a prose summary, the fold keeps a digest plus a line-numbered archive, and the honest comparison is what the panel shows — `vs_compaction_tokens` = estimate − stack. The estimate is fixed in code on purpose: anything that depended on the provider's summarizer would not be reproducible.

**Slow recovery alarm and the one write in the panel.** A fold's cache hit is recovered only when the provider reads the new digest; if that takes more than 3 calls (`RECOVERY_ALARM_CALLS`), the session pays full price for longer than the fold was worth. `foldweb.panel` turns that into one `slow_recovery` alarm per block. The panel is polled every 4 seconds and must stay read-only in normal operation, so the write happens once: the block id is appended to `state["recovery_alarmed"]` and saved with the alarm, and a second poll finds it there. `tests/test_foldweb.TestPanelState` checks warm/cool/cold/none, the savings arithmetic with the stack counted through merge blocks, and that four recovery calls raise exactly one alarm while one call raises none.

**The soak on a real session.** Synthetic exchanges are regular by construction; a real session has paths, errors, long tool arguments, pre-0.6.0 blocks without raw copies and a fold index quoting all of it. `--copy-of <dir>` copies the transcript, `folds/`, `.state/`, `log/` and `config.json` into a temp directory and runs the same random sequence there. Two additions make that meaningful: `op_real_restore` restores the first real block that has a raw copy and checks the spliced transcript against that raw copy item for item, and `copy_ids` (every block the transcript and state mention on arrival) lets the invariant checks ignore pre-existing warnings of the copied session, such as an older block without a raw copy that only becomes visible again after unwrapping a merge. The synthetic `digest()` now copies the index facts (`Facts: …`) so the generated digests satisfy the fact check the way a careful model would.

## Session titles (1.0.1)

FreeHand's `session.info()` computes `title = session.json["title"] or first_user_text(transcript.json)`. A fold
replaces the first user message with the block header, so the derived title became the fold header and changed on
every fold. The fix lives in the addon, not in FreeHand: `ensure_session_title(session_dir)` runs inside the lock
in `apply_fold` and `merge_blocks` before the transcript is rewritten. If `session.json` has no `title` and
`messages.json` has a first message, the first line of it is clipped exactly as FreeHand's `clip_title` clips it
(80 chars, word boundary, ellipsis) and stored as `title`. FreeHand keeps unknown keys in `session.json` (its own
`set_title` and flag writes rewrite the same dict), so the stored title survives. Restore and undo leave it in
place, which is also the title FreeHand would derive once the first message is back.

**Known limit.** Classification is by shape only: an image item whose text is a bare `.png` name but written by something other than `see` would also count as an attachment (harmless: it only means the cut does not land on it).