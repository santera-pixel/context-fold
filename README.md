# Context Fold — FreeHand add-on

Cache-preserving context folding for long FreeHand sessions.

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
| capability line | tells the model what `fh-fold` is and that `[fold]` notices must be followed |

The harness needs no patch: hooks may edit `<session>/transcript.json` while a turn is in flight — FreeHand adopts
the edit (`load_transcript_if_edited`, journal `transcript_edit`) and keeps the in-flight turn's items.

## How a fold happens

The model acts on the **end** of the conversation. A suggestion buried mid-transcript was measured to be ignored
(see `docs/VERIFICATION.md`), so the directive always arrives either as the last message or as the tool result the
model reads right after a refused command:

1. The model calls bash. The `pre_bash` gate sees the foldable span over budget and refuses the command; the
   refusal text *is* the directive: the exact `fh-fold apply <<'FOLDDIGEST' … FOLDDIGEST` command to send next.
2. The model's next call is that command with a 300–900 word digest of the finished turns it chooses to write.
3. `fh-fold` writes `folds/B0001.md` (line-numbered archive of the folded items), replaces them in the transcript
   with `[fold block B0001]` + the digest, and prints a receipt with the new context size.
4. FreeHand adopts the edit and the model re-runs the command it was blocked on.

Turns that never touch bash are covered by the `post_turn` / `on_session_start` notice, which is appended as the
last transcript item so the model sees it before its next request.

When the digest stack itself grows past `merge_hint_tokens`, the gate asks for a tier-2 merge
(`fh-fold merge B0001-B0002` → `M0001`): a digest of digests. Merging rewrites the stack, so it costs one cache
re-read from the merge point; the thresholds keep that rare (about one merge per ten folds at defaults).

## Install

Copy this folder to `~/.freehand/addons/context-fold`, then:

```
freehand addons doctor context-fold
freehand addons reload            # or restart FreeHand
fh-fold config                    # shows the resolved settings
```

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

## CLI

```
fh-fold status [--json]        what Fold sees: foldable span, kept exchange, blocks, merge due, counters
fh-fold apply [--dry-run]      fold the foldable span; digest on stdin (heredoc) or --digest/--digest-file
fh-fold merge B0001-B0002      tier-2 merge of adjacent blocks; digest on stdin
fh-fold show B0001             print a block or its archive header
fh-fold enable | disable       unmute / mute this session
fh-fold config                 resolved settings and where they came from
```

`--session DIR` (before or after the command; with `freehand fold` put it after, e.g. `freehand fold status --session DIR`) — or nothing at all: `$FREEHAND_SESSION` is set by FreeHand for every
bash command the model runs.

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
| `addon.json` | manifest: `pre_bash`, `post_turn`, `on_session_start` hooks, `fh-fold` launcher, kind `CLI` |
| `addon.py` | registration: capability line and `freehand fold` command |
| `foldlib.py` | the engine: analysis, fold, merge, archive rendering, notices, gate, status (stdlib only) |
| `fold.py` | `fh-fold` command line |
| `hook.py` | the three hook entry points (reads the JSON event on stdin) |
| `config.json` | default settings |
| `tests/test_foldlib.py` | 34 offline tests (no FreeHand, no network) |
| `docs/DESIGN.md` | why the fold is shaped this way |
| `docs/VERIFICATION.md` | the measurements behind the numbers above |

Run the tests with `python -m unittest discover -s tests` from this folder.

## Known limits

- The gate only fires when the model calls **bash**. A turn with no bash tool call is folded on the next request that
  does call it (or by the end-of-turn notice in the interactive UI).
- A fold costs one cache re-read of the new digest + the live exchange; a merge costs one re-read from the top. With
  the default thresholds that is ~$0.0005 per fold and ~$0.0008 per merge at this session size.
- Digests are written by the main model in its normal reply, so a fold adds its digest's output tokens
  (~0.0003–0.0005 $ per fold) — far less than a separate summarizer call on the same context would cost.
- Folding cannot help against a provider that does not pin caches; it only makes the prompt head stable enough to
  hit when the provider does.

MIT licensed.
