from pathlib import Path
def sub(path, old, new, name):
    p = Path(path); s = p.read_text(encoding="utf-8")
    assert s.count(old) == 1, (name, s.count(old))
    p.write_text(s.replace(old, new), encoding="utf-8")

sub("addon.json", '"version": "1.0.0"', '"version": "1.0.1"', "ver")
sub("CHANGELOG.md", "## [Unreleased]\n\nNothing yet.\n", """## [Unreleased]

Nothing yet.

## [1.0.1] - 2026-12-20

### Fixed

- Folding used to turn the session's name in the FreeHand sidebar into the fold header (`[fold block B0001] folded
  …`): with no stored title FreeHand names a session after the first user message in `transcript.json`, and a fold
  replaces that message with its block header. Before replacing the transcript, `apply_fold` and `merge_blocks` now
  write the person's real first line (first line of the first `messages.json` record, clipped to 80 chars at a word
  like FreeHand's own titles) into `session.json` as `title` - the field FreeHand's `set_title` uses. An existing
  title is never touched and nothing is written when there are no recorded messages. The five sessions on this
  machine whose titles had already become fold headers were repaired with the same helper.
""", "changelog")
sub("CHANGELOG.md", "[1.0.0]: https://github.com/santera-pixel/context-fold/releases/tag/v1.0.0", """[1.0.1]: https://github.com/santera-pixel/context-fold/releases/tag/v1.0.1
[1.0.0]: https://github.com/santera-pixel/context-fold/releases/tag/v1.0.0""", "chlink")
sub("README.md", "## 1.0.0 criteria\n", """## Session titles (1.0.1)

FreeHand shows a session with no stored `title` under the first user message of `transcript.json`. A fold replaces
that message with the `[fold block …]` header, which made folded sessions appear in the sidebar as
`[fold block B0001] folded 48 items …`. Before writing a fold or a merge, `ensure_session_title()` now stores the
person's real first line (first line of the first `messages.json` record, clipped to 80 chars at a word, as
FreeHand's own titles are) in `session.json` as `title`. An existing title is never changed, and a session with no
`messages.json` is left alone.

## 1.0.0 criteria
""", "readme")
sub("docs/DESIGN.md", "**Known limit.** Classification is by shape only", """## Session titles (1.0.1)

FreeHand's `session.info()` computes `title = session.json["title"] or first_user_text(transcript.json)`. A fold
replaces the first user message with the block header, so the derived title became the fold header and changed on
every fold. The fix lives in the addon, not in FreeHand: `ensure_session_title(session_dir)` runs inside the lock
in `apply_fold` and `merge_blocks` before the transcript is rewritten. If `session.json` has no `title` and
`messages.json` has a first message, the first line of it is clipped exactly as FreeHand's `clip_title` clips it
(80 chars, word boundary, ellipsis) and stored as `title`. FreeHand keeps unknown keys in `session.json` (its own
`set_title` and flag writes rewrite the same dict), so the stored title survives. Restore and undo leave it in
place, which is also the title FreeHand would derive once the first message is back.

**Known limit.** Classification is by shape only""", "design")
p = Path("docs/VERIFICATION.md"); s = p.read_text(encoding="utf-8")
s = s.rstrip("\n") + """

## 16. Session titles after a fold (1.0.1)

- Unit: `tests/test_foldlib.py::TestSessionTitle` (3 tests): a fold stores the real first message in `session.json`
  as `title` (clipped to 80 chars at a word, matching FreeHand's `clip_title`) while the transcript's first user
  item is now the fold block; an existing title is not overwritten; no `messages.json` → no title invented.
- Suite: `python -m unittest discover -s tests` → `Ran 180 tests … OK`.
- Live: on this machine five sessions in `D:\New folder` whose transcript starts with a fold block had no `title`
  and displayed the fold header (`20261220-143119-6ce192` → `[fold block M0004] merged 7 blocks …`, `162705-13f034`,
  `172409-e75de0`, `182546-7c6f7e`, `test-restore-5645`); `ensure_session_title()` repaired all five to their real
  first lines (e.g. `yo, since commandcode plan ran out i switched to openrouter …`, `say, deepseek v4.1 1214 have
  the ability to do parallel tool calling …`), matching what `messages.json` records.
"""
p.write_text(s, encoding="utf-8")
print("ok")
