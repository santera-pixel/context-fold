# Benchmarks: with and without Context Fold

Everything on this page comes from one real working session, `20261220-143119-6ce192`:
FreeHand 0.1.5 with Context Fold 1.0.1, fold budget 12,000 tokens, merge budget 16,000,
model `deepseek/deepseek-v4.1-flash-1214` through the preset `@preset/deep-cheap`.
The snapshot was taken at 2026-12-20 22:40 UTC: 8.17 hours, **1,104 model calls**, 33 folds and
4 merges. The numbers are read from the session's own journal (`model_call` rows) and
`folds/state.json`; nothing here is synthetic.

## Headline

| metric | with Context Fold (measured) | without (counterfactual) |
|---|---:|---:|
| input tokens on the last call | **32,542** | 2,087,963 |
| peak input tokens on one call | 198,654 | 2,087,963 |
| mean input tokens per call | 71,321 | 791,607 |
| calls over a 256,000-token window | 0 | 694 of 1,104 (first at call 411) |
| cache hit rate, mean / last call | 90.6% / 93.6% | not modelled |
| cost of the 1,104 calls | **$0.7609** | $1.7882 cached-price estimate; $30.0854 uncached upper bound |
| tokens folded, raw → digest + index written | 2,121,774 → 66,353 | nothing is folded |

Read as money: the same 1,104 calls cost **57.4% less** with the fold, and that estimate already
gives the without-fold side the cheaper cached price for every extra token it would re-read. If
the growing prefix were re-read at the uncached input price it would cost $30.09, about 39x the
measured bill.

What the savings look like over the session:

![Context size per call, with and without the fold](images/context-with-vs-without.png)

![Cumulative cost, with and without the fold](images/cost-with-vs-without.png)

![Cache hit rate per call; amber marks follow folds](images/cache-hit-per-call.png)

![Where the tokens went: folded raw, digest written, last call with and without fold, compaction estimate](images/savings.png)

## How the without-fold side is computed

- **Growing transcript.** Every fold removed items from the transcript. The without-fold input for
  each call is the measured input plus, for every fold that happened before that call,
  `raw_tokens - (digest_chars + index_chars) / 4` — the tokens those items would still be adding to
  the prompt. Merges are ignored, which is conservative: a merge shrinks the stack further, so the
  true without-fold transcript would be at least this large.
- **Prices.** Per-token prices are fitted by least squares over the session's cached-input,
  uncached-input and output tokens: $0.0013/M cached, $0.0369/M uncached, $0.3283/M output.
  The extra prefix tokens on the without-fold side are charged at the fitted **cached** rate.
- **Compactions are not modelled.** FreeHand's stock autocompaction would step in once the prompt
  passes the window; it rewrites the prompt from the top, loses the cache and (unlike a fold block)
  cannot be restored. That path is not priced above. For scale, `savings.png` shows a rough
  estimate: keeping 10% of a 2,088K-token context leaves about 212K tokens, against 33K with the
  fold.
- **Token estimates.** Digest and index sizes are counted as characters / 4. Measured input tokens
  and costs are the provider's own counts.

## Sheets and raw data

All files live in [`data/`](data/):

| file | rows | what it holds |
|---|---:|---|
| [`data/model-calls.csv`](data/model-calls.csv) | 1,104 | one row per model call: call, ts, turn, model, input, cached, hit_pct, output, cost_usd, folds_done, est_input_without_fold, est_cost_without_fold_usd |
| [`data/folds.csv`](data/folds.csv) | 33 | one row per fold: block, at, items, raw_chars, raw_tokens, digest_chars, index_chars, digest_tokens_est, saved_tokens, archive |
| [`data/summary.csv`](data/summary.csv) | 23 | every headline metric on this page as metric, value |
| [`data/cli/status.txt`](data/cli/status.txt) | — | real `fh-fold status` output at 32 folds |
| [`data/cli/verify.txt`](data/cli/verify.txt) | — | real `fh-fold verify` output: 7 blocks OK, fact-coverage warnings listed |
| [`data/cli/selftest.txt`](data/cli/selftest.txt) | — | real `fh-fold selftest` output: 14 checks ok |

The three CLI transcripts are also rendered as images in the [README](../README.md);
the panel screenshot and the four charts are embedded there and in `docs/images/`.

## Caveats

- One session, one model preset. The direction (the transcript stops growing, the cache stays
  warm) generalizes; the exact percentages depend on how long a session runs and how often it folds.
- The snapshot is 1,104 calls. The panel screenshot in the README was captured minutes later at
  1,116 calls, so its fold all-time totals differ slightly from these sheets.
- The fitted prices are rounded to four decimals, so per-call costs in the CSV can differ from the
  provider's invoice by a cent or two over the whole session.
- The uncached upper bound and the compaction estimate are order-of-magnitude figures, not measured
  bills. The measured columns (`input`, `cached`, `output`, `cost_usd`) and the without-fold
  counterfactual at the cached price are the numbers to rely on.

## Reproduce

```text
python tools/session_report.py <session dir> docs/data
python tools/make_charts.py docs/data docs/images          # needs matplotlib
python tools/make_cli_images.py docs/data/cli docs/images  # needs Pillow
```
