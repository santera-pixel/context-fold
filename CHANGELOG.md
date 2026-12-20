# Changelog

All notable changes to Context Fold are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow [Semantic Versioning](https://semver.org/):
From 1.0.0 on, a major bump means a breaking change to the transcript block format, the state file, the hook
contract or the CLI; 0.x minors were pre-1.0. Dates are the release date (UTC).

## [Unreleased]

Nothing yet.

## [1.0.3] - 2026-12-20

### Changed

- README restructured to be easy to read: screenshots first, a short plain-English description of the add-on, a feature list, the with/without highlights and a minimal install, with links to the details.
- The technical sections moved out of the README into `docs/TECHNICAL.md`: what it wires into FreeHand, how a fold happens, the fold index, replacing compaction, the Fold panel, install, settings, CLI, autonomy, recall/verify/alarms, facts/cache/savings, restore/undo, measured runs, safety, file map, release/CI, session titles, 1.0.0 criteria and known limits.

## [1.0.2] - 2026-12-20

### Added

- Screenshots in `docs/images/` and embedded in the README under **Screenshots and benchmarks**: the refreshed Fold
  popover (now with cache state and savings rows), and real terminal captures of `fh-fold status`, `fh-fold verify`
  and `fh-fold selftest`.
- `docs/BENCHMARKS.md`: one live session measured with and without the fold (1,104 model calls, 8.17 h, 33 folds):
  input tokens on the last call 32,542 vs 2,087,963, cost $0.7609 vs $1.7882, with method and caveats.
- `docs/data/`: the sheets behind the benchmarks — `model-calls.csv`, `folds.csv`, `summary.csv`, and the CLI
  transcripts in `docs/data/cli/`.
- `tools/session_report.py` (stdlib: session journal + fold state → the CSV sheets), `tools/make_charts.py`
  (with/without charts), `tools/make_cli_images.py` (CLI transcript → PNG).
- README: the Fold panel section now documents the **cache** and **savings** rows.

## [1.0.1] - 2026-12-20

### Fixed

- Folding used to turn the session's name in the FreeHand sidebar into the fold header (`[fold block B0001] folded
  …`): with no stored title FreeHand names a session after the first user message in `transcript.json`, and a fold
  replaces that message with its block header. Before replacing the transcript, `apply_fold` and `merge_blocks` now
  write the person's real first line (first line of the first `messages.json` record, clipped to 80 chars at a word
  like FreeHand's own titles) into `session.json` as `title` - the field FreeHand's `set_title` uses. An existing
  title is never touched and nothing is written when there are no recorded messages. The five sessions on this
  machine whose titles had already become fold headers were repaired with the same helper.

## [1.0.0] - 2026-12-20

First stable release. All six [1.0.0 criteria](docs/TECHNICAL.md#100-criteria) hold; the evidence is in
[docs/VERIFICATION.md](docs/VERIFICATION.md) section 15. The code is the 0.9.1 tree unchanged: 1.0.0 is 0.9.1 plus
the release records, the tag on the tip of `main`, and the install-from-URL check run against the tag.

### Added

- README `## 1.0.0 criteria` and `docs/VERIFICATION.md` section 15: the release checklist with the test, soak,
  live-panel, CI and install numbers behind each item.
- Two limits stated explicitly under Known limits: classification of foldable items is by transcript shape only,
  and digest fact coverage is a warning (`facts present/total`), not a guarantee.

### Changed

- `addon.json` version 1.0.0.

## [0.9.1] - 2026-12-20

Gap fill between 0.8.0 and 0.9.0's roadmap: everything the docs promised, tested.

### Added

- `fh-fold verify` checks that each digest mentions the facts its fold index recorded (requests, paths, reported
  tool errors). Missing facts are warnings (`facts 7/11` on the row, `digest does not mention N of M index
  fact(s)`), never problems; merged blocks carry no fact check.
- The fold notice, the compaction note and the gate refusal now tell the model which facts to keep
  (`Keep in the digest: …`), still inside the hook's 1000-character reason limit.
- The add-on capability line advertises `fh-fold show`, `fh-fold find` and `fh-fold verify`.
- The Fold panel shows cache state (`warm` / `cool` / `cold` from the last model call's hit rate) and savings
  against compaction (`folded`, `stack`, `saved %`, `vs_compaction`) through the new `cache` and `savings`
  fields of `/api/workbench/fold`.
- `slow_recovery` alarm: recorded once per block when a fold's cache hit only returns after more than 3 calls.
- `python tools/soak.py --copy-of <session dir>` copies a real session, restores one real block byte-for-byte
  from its raw copy and then runs the random fold/merge/restore/undo sequence on the copy.

### Fixed

- Path detection in the fold index and fact check now accepts forward-slash Windows paths (`C:/proj/x.py`).

## [0.9.0] - 2026-12-20

Release candidate: public repository, CI, changelog, install from URL, soak test, and one data-safety fix the soak
found.

### Fixed

- **Block ids are never reused in a session.** After `restore` or `undo` removed the newest fold (or merge), the next
  fold took the same id (B0001 again) and overwrote its archive (`folds/B0001.md`) and raw copy (`folds/B0001.json`),
  so the earlier folded text was lost. `apply_fold` and `merge_blocks` now allocate from `used_ids()` (visible blocks
  plus every block recorded in `folds/state.json`: folds, merges, history), and `status` / the notices suggest the
  same next id. A fold that crashed before the transcript write leaves an orphan id pair that the retry overwrites
  with the same id, as before.

### Added

- `tools/soak.py`: seeded randomized soak test. It drives a synthetic session through exchanges, folds, merges,
  restores and undos, then checks after every step that nothing was lost (every written marker is still in the
  transcript, an archive or a raw copy), that `verify` is ok with no warnings, `block_health` is ok, `status` and the
  panel payload build, fold/merge/restore/undo splice the transcript exactly, `find` reaches archived markers, and
  that at the end every block can be restored and every marker is back in the transcript. `--cycles N --seed S
  --keep --verbose`, exit 1 on any violation. 60 cycles take about 3 s.
- `.github/workflows/ci.yml`: the unit suite (verbatim `python -m unittest discover -s tests -v`) plus a 40-cycle
  soak on Ubuntu, Windows and macOS with Python 3.10–3.13. stdlib only, no install step.
- `CHANGELOG.md` (this file).
- `tests/test_soak.py` (4 tests): fold after restore gets B0002 and leaves the B0001 archive/raw byte-identical;
  merge after undo gets M0002; `used_ids` / `next_fold_id` / status `next_block`; the soak tool runs clean.

### Changed

- `addon.json` version `0.9.0`.
- `config.json` now lists the 0.7.0 autonomy keys (`proactive_pct`, `proactive_cap_pct`, `context_window`,
  `gate_allow`, `gate_ttl_s`) with their defaults, so the resolved settings can be edited in one place.
- README: install from the public repository (`freehand addons install <url>`), update, CI and changelog links, soak
  instructions; the old `freehand addons reload` line (no such subcommand) is replaced.

## [0.8.0] - 2026-12-20

Recall and quality: search what was folded, audit the stack, see what happened.

### Added

- `fh-fold find PATTERN` / `find_in_session`: searches every `folds/*.md` archive line (the archive's own
  `NNNNNN|` line number, the item bar it belongs to, optional ±context lines) and then every block digest. `--regex`,
  `--case-sensitive`, `--limit N`, `--context N`, `--json`. Text output shortens lines over 240 chars and ends with
  the `sed -n '<line>p'` / `fh-fold show <BLOCK>` footer.
- `fh-fold verify [BLOCK]` / `verify_session`: read-only audit of digests, archives, raw copies, restorability,
  merge raws and orphan files in `folds/`; rc 1 when problems are found. `--json` for the full report.
- `block_health`: the cheap existence check the panel polls.
- Alarms: `_alarm(state, kind, detail)` appends to `state["alarms"]` (capped at 100) for `gate`, `gate_bypass`,
  `compact_defer`, `nudge`, `merge_nudge`; `alarms_summary` counts them; `status` prints `alarms: N (kinds) · last …`
  and a health line when unhealthy.
- Fold panel: history box (last 8 folds/merges, newest first, with tokens, cache hit, recovery in calls and the time),
  alarm box, and an amber chip when `health` is not ok. Payload gains `history` (last 20, chronological), `alarms`,
  `health`.

### Fixed

- `verify` no longer warns about state entries whose blocks are no longer in the transcript (restored/undone blocks).

## [0.7.0] - 2026-12-20

Autonomy: fold when the context is filling up, not only when the raw span is over budget; and make the gate safe.

### Added

- Attachment classification (`is_attachment`, `is_request` excludes it): a `freehand see` image message is not a
  user request, so screenshots no longer move the fold cut.
- Proactive fold: `context_usage` reads the harness context note (`context X / Y tokens`) when it is newer than the
  stack, `session_window` reads `context_window` from the settings or the session `config.json`, and `fold_due`
  returns the reason a fold is due: over `budget_tokens`, over `proactive_pct` % of the window, or over
  `proactive_cap_pct` % of the window. The reason is interpolated into the nudge, gate and compaction texts.
- `gate_allow` (regexes for commands that always run), `gate_ttl_s` (one command runs after the gate has been held
  this long, then it re-arms), `FH_FOLD_GATE=0` to switch the gate off for a shell.
- `hook.py` fails open: if foldlib cannot be imported or `fh-fold` cannot be found, the hooks exit 0 instead of
  blocking every command.

### Fixed

- The merge hint named an invalid range (`M0001-B0014`) for three or more blocks; it now lists ids separated by spaces.

## [0.6.0] - 2026-12-20

Reversibility: folds are no longer one-way.

### Added

- Raw copy per fold (`folds/<BID>.json`) and per merge (`ids` + the merged block items).
- `fh-fold restore <BLOCK>` puts the raw items back in place of the block; a block inside a merge unwraps the merge
  first; nested merges unwind in order. `fh-fold undo` restores the block produced by the most recent fold or merge.
  Both accept `--dry-run` and write a `restores` entry plus history.
- Apply/merge/restore run under a session lock (`folds/.lock`, `msvcrt` on Windows, `fcntl` elsewhere) with a
  compare-and-write check of the transcript, so a fold never overwrites a transcript that changed while it ran.

## [0.5.0] - 2026-12-20

Zero FreeHand core edits.

### Added

- `corebridge.py`: runtime bridge that wraps `session.refresh_capabilities` (frozen prompt head), `hooks.attach`
  (adds the compaction wrapper) and `Agent.compact_context` (deferral to Context Fold, with a veto counter) inside
  the add-on process. `fh-fold selftest` (14 checks) verifies the wrappers and both behaviours.
- `fh-fold status` reports the integration mode (runtime / patch / none).
- `patches/freehand-0.1.5-context-fold.patch` kept as an optional legacy route.

## [0.4.1] - 2026-12-20

### Added

- The Fold chip moves into the shared rail under the composer and follows `freehand-state`.
- A screenshot of the panel in `docs/fold-panel.png`.

## [0.4.0] - 2026-12-20

### Added

- Deterministic fold index appended under every digest by `fh-fold` (user requests, shell commands, file paths, tool
  errors, item ranges) so a digest cannot lose those facts.
- Heredoc guard: a digest line that is exactly `FOLDDIGEST` / `FOLDMERGE` is refused.
- `fh-fold status --json` telemetry: foldable / kept / stack token estimates, next block, merge due, undo candidate.

## [0.3.1] - 2026-12-20

### Added

- Compaction handover: the `before_compaction` hook defers FreeHand's compaction while a fold can handle it.
- Fold panel (chip + popover, `/api/workbench/fold`): context used/window/left, foldable span, cache-hit chart, last
  fold cost.
- `docs/DESIGN.md` and `docs/VERIFICATION.md`; frozen prompt patch for FreeHand 0.1.5.

## [0.2.0] - 2026-12-20

First working release.

### Added

- Cache-preserving context fold: finished turns before the current request become one digest block (B0001…), raw
  text in a searchable line-numbered archive `folds/<BID>.md`.
- Tier-2 merge of adjacent blocks (M0001…).
- `fh-fold` CLI: `status`, `apply`, `merge`, `show`, `enable`, `disable`, `config`, `selftest`.
- Four hooks (`pre_bash` gate with `[fold] REQUIRED NOW`, `post_turn` notice, `on_session_start`,
  `before_compaction`) and the `freehand fold` command / `fold` workbench action.
- `addon.json`, `config.json`, offline tests under `tests/`.

[Unreleased]: https://github.com/santera-pixel/context-fold/compare/v1.0.0...HEAD
[1.0.1]: https://github.com/santera-pixel/context-fold/releases/tag/v1.0.1
[1.0.0]: https://github.com/santera-pixel/context-fold/releases/tag/v1.0.0
[0.9.1]: https://github.com/santera-pixel/context-fold/releases/tag/v0.9.1
[0.9.0]: https://github.com/santera-pixel/context-fold/releases/tag/v0.9.0
[0.8.0]: https://github.com/santera-pixel/context-fold/releases/tag/v0.8.0
[0.7.0]: https://github.com/santera-pixel/context-fold/releases/tag/v0.7.0
[0.6.0]: https://github.com/santera-pixel/context-fold/releases/tag/v0.6.0
[0.5.0]: https://github.com/santera-pixel/context-fold/releases/tag/v0.5.0
[0.4.1]: https://github.com/santera-pixel/context-fold/releases/tag/v0.4.1
[0.4.0]: https://github.com/santera-pixel/context-fold/releases/tag/v0.4.0
[0.3.1]: https://github.com/santera-pixel/context-fold/releases/tag/v0.3.1
[0.2.0]: https://github.com/santera-pixel/context-fold/releases/tag/v0.2.0
