"""Context Fold core: cache-preserving context folding for FreeHand sessions (Python standard library only).

A FreeHand transcript is an append-only list of chat items. A fold takes every raw item before the last user
request (the "foldable span"), writes those items to a line-numbered archive under <session>/folds/B0001.md and
replaces them in the transcript with one user-role digest block. The system prompt and the blocks already in the
stack are never rewritten, so the provider's prompt cache still matches the whole kept prefix; only the new digest
block plus the current exchange (the "residue") are read at full price.

Used by fold.py (the fh-fold command), hook.py (the post_turn / on_session_start notice) and addon.py.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

BLOCK_PREFIX = "[fold block "
NUDGE_PREFIX = "[fold]"
NOTE_PREFIX = "[harness]"
FOLDS_DIRNAME = "folds"
STATE_NAME = "state.json"
DISABLED_MARKER = "DISABLED"
BLOCK_RE = re.compile(r"^\[fold block ((?:B|M)\d+)\]")

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "budget_tokens": 12000,
    "min_fold_tokens": 400,
    "remind_growth": 1.2,
    "chars_per_token": 4.0,
    "merge_hint_tokens": 16000,
    "digest_min_chars": 120,
    "digest_target_words": [300, 900],
    "gate_max_blocks": 6,
    "compact_veto_max": 3,
    "auto_index": True,
    "proactive_pct": 85,
    "proactive_cap_pct": 30,
    "gate_allow": [],
    "gate_ttl_s": 300,
}


class FoldError(Exception):
    """A refusal with a message meant for the model (printed as-is, non-zero exit)."""


# ---- locations and configuration -------------------------------------------------------------------------------- #

def freehand_home() -> Path:
    return Path(os.environ.get("FREEHAND_HOME") or (Path.home() / ".freehand"))


def addon_root() -> Path:
    return Path(__file__).resolve().parent


def resolve_session(explicit: str | os.PathLike[str] | None = None) -> Path:
    """The session directory: --session DIR, else $FREEHAND_SESSION (set by FreeHand for every bash command)."""
    if explicit:
        p = Path(explicit).expanduser()
    else:
        env = os.environ.get("FREEHAND_SESSION") or ""
        if not env:
            raise FoldError("no session: set FREEHAND_SESSION or pass --session DIR")
        p = Path(env)
    if not p.is_dir():
        raise FoldError(f"session directory not found: {p}")
    return p


def _config_paths(session_dir: Path | None) -> list[Path]:
    out: list[Path] = []
    env = os.environ.get("FOLD_CONFIG")
    if env:
        out.append(Path(env))
    out.append(addon_root() / "config.json")
    if session_dir is not None:
        out.append(Path(session_dir) / FOLDS_DIRNAME / "config.json")
    return out


def load_config(session_dir: Path | None = None) -> dict[str, Any]:
    """Defaults <- add-on config.json <- session folds/config.json (and $FOLD_CONFIG first of all)."""
    cfg = dict(DEFAULTS)
    for path in _config_paths(session_dir):
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if not str(k).startswith("_")})
    return cfg


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fmt_k(n: float) -> str:
    return f"{n / 1000:.1f}K" if n >= 1000 else f"{int(round(n))}"


# ---- item classification ---------------------------------------------------------------------------------------- #

def item_text(item: dict[str, Any]) -> str:
    content = item.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for p in content:
            if isinstance(p, dict):
                parts.append(str(p.get("text") or p.get("content") or ""))
            else:
                parts.append(str(p))
        return "\n".join(parts)
    return ""


def is_block(item: Any) -> bool:
    return isinstance(item, dict) and item.get("role") == "user" and item_text(item).startswith(BLOCK_PREFIX)


def block_id(item: dict[str, Any]) -> str:
    m = BLOCK_RE.match(item_text(item))
    return m.group(1) if m else ""


def is_nudge(item: Any) -> bool:
    return isinstance(item, dict) and item.get("role") == "user" and item_text(item).startswith(NUDGE_PREFIX)


def is_note(item: Any) -> bool:
    return isinstance(item, dict) and item.get("role") == "user" and item_text(item).startswith(NOTE_PREFIX)


IMAGE_PART_TYPES = ("input_image", "image", "image_url")
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp")


def _image_parts(content: list[Any]) -> int:
    n = 0
    for part in content:
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").lower() not in IMAGE_PART_TYPES:
            continue
        if part.get("image_url") or part.get("url") or part.get("data") or part.get("source"):
            n += 1
    return n


def _label_text(content: list[Any]) -> str:
    labels = []
    for part in content:
        if isinstance(part, dict) and str(part.get("type") or "").lower() == "text":
            labels.append(str(part.get("text") or ""))
    return "; ".join(labels)


def _is_image_label(seg: str, truncated: bool = False) -> bool:
    if not seg or seg != seg.strip() or any(c in seg for c in "/\\:*?\"<>|"):
        return False
    low = seg.lower()
    if low.endswith(IMAGE_SUFFIXES) and len(seg) > low.rfind("."):
        return True
    return truncated and len(seg) >= 2


def is_attachment(item: Any) -> bool:
    """A pure image attachment written by "freehand see": a user item whose text is only bare image file names
    ("shot.png" or "a.png; b.png", joined by "; " and cut at 400 chars) next to the image parts. It carries no
    request, so it must never move the fold cut nor be kept in the raw tail."""
    if not isinstance(item, dict) or item.get("role") != "user":
        return False
    content = item.get("content")
    if not isinstance(content, list) or not _image_parts(content):
        return False
    text = _label_text(content)
    if not text or len(text) > 400 or chr(10) in text or chr(13) in text or chr(9) in text:
        return False
    segs = text.split("; ")
    cut = len(text) == 400
    for i, seg in enumerate(segs):
        if not _is_image_label(seg, truncated=cut and i == len(segs) - 1):
            return False
    return True


def is_request(item: Any) -> bool:
    """A real user request: a user-role item that is not a fold block, a fold notice, a harness note or a bare
    image attachment."""
    return (isinstance(item, dict) and item.get("role") == "user"
            and not is_block(item) and not is_nudge(item) and not is_note(item) and not is_attachment(item))


def item_chars(item: dict[str, Any]) -> int:
    """How much of the context an item occupies, counted the way the request serializer would send it."""
    return len(json.dumps(item, ensure_ascii=False))


def est_tokens(chars: float, cfg: dict[str, Any] | None = None) -> int:
    per = float((cfg or DEFAULTS).get("chars_per_token") or 4.0)
    return int(round(chars / per))


# ---- the fold plan ----------------------------------------------------------------------------------------------- #

@dataclass
class Analysis:
    """What a transcript looks like to Context Fold right now."""
    n: int
    cut: int | None                     # index of the last user request; items[cut:] is the raw exchange kept as is
    foldable: list[int] = field(default_factory=list)   # raw items before cut: what a fold would digest
    blocks: list[tuple[int, str]] = field(default_factory=list)   # (index, id) of fold blocks in the transcript
    foldable_chars: int = 0
    foldable_tokens: int = 0
    kept_chars: int = 0                 # items[cut:]: the current exchange, never folded
    kept_tokens: int = 0
    stack_chars: int = 0                # the digest blocks that survive the fold
    stack_tokens: int = 0
    total_chars: int = 0
    total_tokens: int = 0
    next_num: int = 1

    @property
    def next_id(self) -> str:
        return f"B{self.next_num:04d}"

    @property
    def span(self) -> tuple[int, int] | None:
        return (self.foldable[0], self.foldable[-1]) if self.foldable else None


def analyze(items: Sequence[dict[str, Any]], cfg: dict[str, Any] | None = None) -> Analysis:
    cfg = cfg or DEFAULTS
    n = len(items)
    cut: int | None = None
    for i in range(n - 1, -1, -1):
        if is_request(items[i]):
            cut = i
            break
    blocks = [(i, block_id(it)) for i, it in enumerate(items) if is_block(it)]
    if cut is None:
        foldable: list[int] = []
    else:
        foldable = [i for i in range(cut) if not is_block(items[i])]
    kept = list(items[cut:]) if cut is not None else list(items)
    kept_blocks = [items[i] for i, _ in blocks if cut is not None and i < cut]
    nums = [int(b[1:]) for _, b in blocks if b and b[0] == "B" and b[1:].isdigit()]
    return Analysis(
        n=n, cut=cut, foldable=foldable, blocks=blocks,
        foldable_chars=sum(item_chars(items[i]) for i in foldable),
        foldable_tokens=est_tokens(sum(item_chars(items[i]) for i in foldable), cfg),
        kept_chars=sum(item_chars(it) for it in kept),
        kept_tokens=est_tokens(sum(item_chars(it) for it in kept), cfg),
        stack_chars=sum(item_chars(it) for it in kept_blocks),
        stack_tokens=est_tokens(sum(item_chars(it) for it in kept_blocks), cfg),
        total_chars=sum(item_chars(it) for it in items),
        total_tokens=est_tokens(sum(item_chars(it) for it in items), cfg),
        next_num=(max(nums) + 1) if nums else 1,
    )


_BID_RE = re.compile(r"^([BM])([0-9]+)$")


def used_ids(session_dir: Path, items: Iterable[dict[str, Any]] = ()) -> dict[str, int]:
    """Highest B/M number ever used in this session: visible blocks plus state (folds, merges, history). Ids are
    never reused, so a restored block's archive and raw copy stay intact (0.9.0). Files in folds/ are not counted:
    a fold that crashed before the transcript write leaves an orphan pair that the retry overwrites with the same id."""
    top = {"B": 0, "M": 0}

    def bump(bid: Any) -> None:
        m = _BID_RE.match(str(bid or "").strip().upper())
        if m:
            top[m.group(1)] = max(top[m.group(1)], int(m.group(2)))

    for it in items or ():
        if is_block(it):
            bump(block_id(it))
    state = load_state(session_dir)
    for f in state.get("folds") or []:
        if isinstance(f, dict):
            bump(f.get("block"))
    for mg in state.get("merges") or []:
        if isinstance(mg, dict):
            bump(mg.get("block"))
            for b in mg.get("merged") or []:
                bump(b)
    for h in state.get("history") or []:
        if isinstance(h, dict):
            bump(h.get("block"))
            for key in ("restored", "expanded", "merged"):
                v = h.get(key)
                if isinstance(v, (list, tuple)):
                    for b in v:
                        bump(b)
    return top


def next_fold_id(session_dir: Path, items: Sequence[dict[str, Any]] | None = None,
                 an: Analysis | None = None) -> str:
    """The next fold block id: never a B id that was used before in this session."""
    if items is None:
        items = load_transcript(transcript_path(session_dir))[1]
    an = an or analyze(items, load_config(session_dir))
    return f"B{max(an.next_num, used_ids(session_dir, items)['B'] + 1):04d}"


def next_merge_id(session_dir: Path, items: Sequence[dict[str, Any]] | None = None) -> str:
    """The next merge block id: never an M id that was used before in this session."""
    if items is None:
        items = load_transcript(transcript_path(session_dir))[1]
    nums = [int(block_id(it)[1:]) for it in items
            if is_block(it) and block_id(it)[0] == "M" and block_id(it)[1:].isdigit()]
    return f"M{max((max(nums) + 1) if nums else 1, used_ids(session_dir, items)['M'] + 1):04d}"


def verify_split(items: Sequence[dict[str, Any]], cut: int) -> list[str]:
    """Errors that would make a fold at *cut* produce an invalid conversation."""
    errs: list[str] = []
    if cut < 0 or cut >= len(items):
        return [f"cut {cut} is outside the transcript ({len(items)} items)"]
    if not is_request(items[cut]):
        errs.append(f"item {cut} is not a user request (role={items[cut].get('role')!r}); a fold must start the raw tail at a user message")
    pending: set[str] = set()
    for i in range(cut):
        it = items[i]
        role = it.get("role")
        if role == "assistant":
            for tc in it.get("tool_calls") or []:
                pending.add(str(tc.get("id") or ""))
        elif role == "tool":
            pending.discard(str(it.get("tool_call_id") or ""))
    if pending:
        errs.append(f"cut {cut} splits {len(pending)} tool call(s) from their results: {sorted(pending)[:4]}")
    return errs


def verify_items(items: Sequence[dict[str, Any]]) -> list[str]:
    """Structural sanity of a whole transcript: every tool result answers an earlier call, every call has a result."""
    errs: list[str] = []
    pending: dict[str, int] = {}
    for i, it in enumerate(items):
        role = it.get("role") if isinstance(it, dict) else None
        if role == "assistant":
            for tc in it.get("tool_calls") or []:
                pending[str(tc.get("id") or "")] = i
        elif role == "tool":
            cid = str(it.get("tool_call_id") or "")
            if cid in pending:
                del pending[cid]
            else:
                errs.append(f"item {i}: tool result {cid or '(no id)'} has no earlier tool call")
        elif role == "user" and pending:
            errs.append(f"item {i}: user message while {len(pending)} tool call(s) from item {min(pending.values())} have no result")
            pending.clear()
    if pending:
        errs.append(f"{len(pending)} tool call(s) without a result (from item {min(pending.values())})")
    return errs


# ---- transcript file io ------------------------------------------------------------------------------------------ #

def transcript_path(session_dir: Path) -> Path:
    return Path(session_dir) / "transcript.json"


def load_transcript(path: Path) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """The transcript as a list of items. A missing file is an empty transcript, not an error."""
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, []
    data = json.loads(raw)
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise FoldError(f"{path} does not hold a transcript (expected {{\"items\": [{{...}}, ...]}})")
    return (data if isinstance(data, dict) else None), items


def atomic_write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def write_transcript(path: Path, items: Sequence[dict[str, Any]]) -> None:
    # Same shape FreeHand writes (indent=1, ensure_ascii=False): readable, diffable, adopted by sha comparison.
    atomic_write_text(path, json.dumps({"items": list(items)}, indent=1, ensure_ascii=False) + "\n")


# ---- the session lock and raw copies (0.6.0) ---------------------------------------------------------------------- #

LOCK_NAME = ".lock"


if os.name == "nt":
    import msvcrt

    def _try_lock(fh):
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(fh):
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _try_lock(fh):
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fh):
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


@contextmanager
def session_lock(session_dir: Path, timeout: float = 15.0):
    """One writer at a time per session: fold, merge, restore and undo take this lock around their writes.
    Cross-platform (msvcrt byte lock on Windows, flock elsewhere); waits up to `timeout` seconds, then refuses."""
    d = folds_dir(session_dir)
    d.mkdir(parents=True, exist_ok=True)
    path = d / LOCK_NAME
    fh = open(path, "a+b")
    got = False
    try:
        fh.seek(0, os.SEEK_END)
        if fh.tell() == 0:
            fh.write(b"0")
            fh.flush()
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            try:
                _try_lock(fh)
                got = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise FoldError(f"another fh-fold operation is writing this session ({path.as_posix()} is locked); "
                                    f"waited {timeout:.1f}s, nothing was written. Try again in a moment.") from None
                time.sleep(0.05)
        yield
    finally:
        if got:
            try:
                _unlock(fh)
            except OSError:
                pass
        fh.close()


def raw_path(session_dir: Path, bid: str) -> Path:
    """The exact raw copy next to the line-numbered archive: folds/<BID>.json (what restore puts back)."""
    return folds_dir(session_dir) / f"{bid}.json"


def _write_raw(session_dir: Path, payload: dict[str, Any]) -> str:
    bid = str(payload["block"])
    rel = f"{FOLDS_DIRNAME}/{bid}.json"
    atomic_write_text(raw_path(session_dir, bid), json.dumps(payload, ensure_ascii=False) + chr(10))
    return rel


def write_raw_fold(session_dir: Path, bid: str, *, at: str, items: Sequence[dict[str, Any]]) -> str:
    return _write_raw(session_dir, {"version": 1, "kind": "fold", "block": bid, "at": at, "items": list(items)})


def write_raw_merge(session_dir: Path, bid: str, *, at: str, ids: Sequence[str],
                    blocks: Sequence[dict[str, Any]]) -> str:
    return _write_raw(session_dir, {"version": 1, "kind": "merge", "block": bid, "at": at, "ids": list(ids),
                                    "blocks": list(blocks)})


# ---- archive rendering ------------------------------------------------------------------------------------------- #

_BAR = "════════"


def _tool_names(items: Sequence[dict[str, Any]]) -> dict[str, str]:
    names: dict[str, str] = {}
    for it in items:
        for tc in (it.get("tool_calls") or []):
            fn = tc.get("function") or {}
            if tc.get("id"):
                names[str(tc["id"])] = str(fn.get("name") or "")
    return names


def render_archive(items: Sequence[dict[str, Any]], indices: Iterable[int], *, block: str, session: str,
                   at: str, tokens: int) -> str:
    """Line-numbered plain text of every folded item, so grep -n and sed -n can bring any of it back."""
    idx = list(indices)
    names = _tool_names(items)
    lines: list[str] = [
        f"# Context Fold archive {block} · session {session} · {at}",
        f"# {len(idx)} folded transcript items ({idx[0] if idx else 0}–{idx[-1] if idx else 0}) · ~{tokens} est. tokens",
        "# line-numbered plain text: grep -n \"pattern\" <this file>  ·  sed -n '120,180p' <this file>",
        "",
    ]
    for i in idx:
        it = items[i]
        role = str(it.get("role") or "?")
        label = role
        if role == "tool":
            cid = str(it.get("tool_call_id") or "")
            label = f"tool result · {names.get(cid) or 'tool'} · {cid}"
        lines.append(f"{_BAR} item {i} · {label} {_BAR}")
        txt = item_text(it)
        if txt:
            lines.extend(txt.splitlines() or [""])
        reason = it.get("reasoning_content")
        if isinstance(reason, str) and reason.strip():
            lines.append("[reasoning]")
            lines.extend(reason.splitlines())
        for tc in (it.get("tool_calls") or []):
            fn = tc.get("function") or {}
            lines.append(f"[tool call {tc.get('id') or ''} · {fn.get('name') or '?'}]")
            args = fn.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    pass
            if isinstance(args, (dict, list)):
                lines.extend(json.dumps(args, ensure_ascii=False, indent=1).splitlines())
            elif args is not None:
                lines.extend(str(args).splitlines())
        lines.append("")
    return "".join(f"{n:06d}| {line}\n" for n, line in enumerate(lines, 1))


def block_header(bid: str, an: Analysis, at: str, archive: str) -> str:
    span = an.span or (0, 0)
    return (f"[fold block {bid}] folded {len(an.foldable)} items · transcript items {span[0]}–{span[1]} (numbering "
            f"before this fold) · ~{fmt_k(an.foldable_tokens)} tokens est. · {at} · archive: {archive}")


def make_block(bid: str, header: str, digest: str, index: str = "") -> dict[str, Any]:
    body = digest.strip()
    if index.strip():
        body += "\n\n" + index.strip()
    return {"role": "user", "content": header + "\n\n" + body}


# ---- fold -------------------------------------------------------------------------------------------------------- #

@dataclass
class FoldResult:
    block_id: str
    items: list[dict[str, Any]]
    archive_path: str | None
    receipt: str
    stats: dict[str, Any]


def _clip_title(line: str, limit: int = 80) -> str:
    """Match FreeHand's session title clipping: at most 80 chars, cut at a word, with an ellipsis."""
    if len(line) <= limit:
        return line
    cut = line[:limit - 1]
    space = cut.rfind(" ")
    if space > limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:-") + chr(8230)


def _session_title_text(session_dir: Path) -> str:
    """The person's first message from messages.json (FreeHand's record of what they typed), first line only."""
    try:
        records = json.loads((Path(session_dir) / "messages.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    for rec in records if isinstance(records, list) else []:
        text = rec.get("text") if isinstance(rec, dict) else None
        if isinstance(text, str) and text.strip():
            line = text.strip().splitlines()[0].strip()
            return _clip_title(line) if line else ""
    return ""


def ensure_session_title(session_dir: Path) -> str | None:
    """FreeHand shows a session with no stored title under the first user message in transcript.json. A fold
    replaces that message with a [fold block ...] header, which would turn the session's name in the sidebar into
    the fold header. Store the person's real first line in session.json (the field FreeHand's own set_title uses)
    before that happens. An existing title is never touched. Returns the title written, or None."""
    session_dir = Path(session_dir)
    path = session_dir / "session.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("title"):
        return None
    title = _session_title_text(session_dir)
    if not title:
        return None
    data["title"] = title
    atomic_write_text(path, json.dumps(data, indent=1) + chr(10))
    return title


def check_digest(digest: str, cfg: dict[str, Any], an: Analysis | None, force: bool = False) -> str:
    digest = (digest or "").strip()
    if not digest:
        raise FoldError("empty digest: nothing was folded. Write the digest inside the heredoc or pass --digest-file PATH.")
    for marker in ("FOLDDIGEST", "FOLDMERGE"):
        if any(line.strip() == marker for line in digest.splitlines()):
            raise FoldError(f"the digest has a line that is exactly {marker}: that would end the heredoc early and "
                            "run the rest as shell commands. Remove or reword that line and send the fold again.")
    need = int(cfg.get("digest_min_chars") or 0)
    if not force and len(digest) < need:
        span = f" a {fmt_k(an.foldable_tokens)}-token span" if an and an.foldable_tokens else " the folded span"
        raise FoldError(f"the digest is only {len(digest)} chars — too short to stand in for{span}. "
                        f"Write a real digest (at least {need} chars; paths, ids, numbers, decisions, open threads), "
                        "or pass --force if this is deliberate.")
    return digest


def count_classes(items: Sequence[dict[str, Any]], indices: Iterable[int]) -> dict[str, int]:
    out: dict[str, int] = {}
    for i in indices:
        it = items[i]
        role = str(it.get("role") or "?")
        if role == "user":
            role = "note" if is_note(it) else "request" if is_request(it) else "user"
        out[role] = out.get(role, 0) + 1
    return out


INDEX_HEAD = "— fold index (written by fh-fold, not by the model) —"
_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\x22\x27`<>|]+|(?:[\w.\-]+/)+[\w.\-]+")
_ERROR_RE = re.compile(r"(?i)\b(traceback|error|exception|failed|failure|not found|no such file|denied|exit code [1-9]\d*|[a-z_]*error|[a-z_]*exception)\b")


def _short(text: Any, limit: int) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "…"


def _bash_command(args: Any) -> str:
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return args
    return str(args.get("command") or "") if isinstance(args, dict) else ""


def index_facts(items: Sequence[dict[str, Any]], indices: Iterable[int]) -> dict[str, Any]:
    """The facts an agent needs kept from a folded span, pulled out by rule rather than by the model: the user's
    requests verbatim, the commands it ran, the paths it touched, the tool errors it saw."""
    facts: dict[str, Any] = {"requests": [], "tools": {}, "bash": [], "paths": [], "errors": [], "counts": {}}
    seen_paths: set[str] = set()
    seen_err: set[str] = set()
    for i in indices:
        it = items[i]
        role = str(it.get("role") or "?")
        facts["counts"][role] = facts["counts"].get(role, 0) + 1
        txt = item_text(it)
        if is_request(it):
            facts["requests"].append((i, _short(txt, 180)))
        for tc in (it.get("tool_calls") or []):
            fn = tc.get("function") or {}
            name = str(fn.get("name") or "?")
            facts["tools"][name] = facts["tools"].get(name, 0) + 1
            cmd = _bash_command(fn.get("arguments"))
            if name == "bash" and cmd:
                line = _short(cmd.splitlines()[0], 90)
                hit = next((b for b in facts["bash"] if b[0] == line), None)
                if hit:
                    facts["bash"][facts["bash"].index(hit)] = (line, hit[1] + 1)
                else:
                    facts["bash"].append((line, 1))
        if role in ("assistant", "tool"):
            for m in _PATH_RE.finditer(txt):
                p = m.group(0).rstrip(").,;:'\"")
                if not p or not any(ch.isalpha() for ch in p) or p in seen_paths:
                    continue
                if txt[max(0, m.start() - 2):m.start()] in ("//", "/") or txt[max(0, m.start() - 1):m.start()] == "/":
                    continue                       # part of a URL, not a path
                seen_paths.add(p)
                facts["paths"].append(p)
        if role == "tool" and txt:
            hit = None
            for line in txt.splitlines():
                if _ERROR_RE.search(line):
                    hit = _short(line, 110)          # the last match: a traceback ends with its real error
            if hit and hit not in seen_err:
                seen_err.add(hit)
                facts["errors"].append(hit)
    return facts


def render_index(facts: dict[str, Any], *, requests_max: int = 12, bash_max: int = 8, paths_max: int = 15,
                 errors_max: int = 5) -> str:
    """The deterministic fold index: plain text appended under the digest inside every block."""
    out = [INDEX_HEAD]
    reqs = facts["requests"]
    if reqs:
        out.append("user requests in this span (verbatim, shortened):")
        out.extend(f"  · item {i}: \u201c{t}\u201d" for i, t in reqs[:requests_max])
        if len(reqs) > requests_max:
            out.append(f"  · … {len(reqs) - requests_max} more requests are in the archive")
    tools = facts["tools"]
    if tools:
        out.append("tool calls: " + ", ".join(f"{n} × {c}" for n, c in sorted(tools.items(), key=lambda kv: -kv[1])))
    if facts["bash"]:
        shown = facts["bash"][:bash_max]
        out.append("bash commands: " + "; ".join(f"\u201c{c}\u201d" + (f" ×{k}" if k > 1 else "") for c, k in shown)
                   + (f" (+{len(facts['bash']) - len(shown)} more)" if len(facts["bash"]) > len(shown) else ""))
    if facts["paths"]:
        shown = facts["paths"][:paths_max]
        out.append("paths mentioned: " + ", ".join(shown)
                   + (f" (+{len(facts['paths']) - len(shown)} more)" if len(facts["paths"]) > len(shown) else ""))
    if facts["errors"]:
        out.append("tool results reporting errors:")
        out.extend(f"  · {e}" for e in facts["errors"][:errors_max])
    if len(out) == 1:
        return ""
    return "\n".join(out)


def auto_index(items: Sequence[dict[str, Any]], indices: Iterable[int], cfg: dict[str, Any] | None = None) -> str:
    """The fold index for a fold, or "" when auto_index is off in the settings."""
    if not (cfg or DEFAULTS).get("auto_index", True):
        return ""
    return render_index(index_facts(items, indices))


def merge_index(merged_items: Sequence[dict[str, Any]]) -> str:
    """The fold index for a merge: each merged block's header (span, tokens, date, archive) kept as plain lines."""
    lines = [INDEX_HEAD, "blocks merged (their digests are summarized above; their full text is in the archives):"]
    for it in merged_items:
        txt = item_text(it)
        lines.append("  · " + _short(txt.splitlines()[0] if txt else "", 240))
    return "\n".join(lines)


def apply_fold(session_dir: Path, *, digest: str, cfg: dict[str, Any] | None = None, dry_run: bool = False,
               force: bool = False, at: str | None = None) -> FoldResult:
    """Fold the foldable span into one digest block. With dry_run nothing is written."""
    session_dir = Path(session_dir)
    cfg = cfg or load_config(session_dir)
    path = transcript_path(session_dir)
    _, items = load_transcript(path)
    an = analyze(items, cfg)
    if an.cut is None:
        raise FoldError("nothing to fold: the transcript has no user request yet (no boundary to fold at)")
    if not an.foldable:
        raise FoldError("nothing to fold: everything before the current request is already a fold block "
                        "(the raw span before your request is empty)")
    if an.foldable_tokens < int(cfg.get("min_fold_tokens") or 0) and not force:
        raise FoldError(f"nothing worth folding: the foldable span is only ~{an.foldable_tokens} tokens "
                        f"(min_fold_tokens={cfg.get('min_fold_tokens')}); fold later, or pass --force")
    errs = verify_split(items, an.cut)
    if errs:
        raise FoldError("refusing to fold: " + "; ".join(errs))
    digest = check_digest(digest, cfg, an, force)
    at = at or utcnow()
    bid = next_fold_id(session_dir, items, an)
    archive_rel = f"{FOLDS_DIRNAME}/{bid}.md"
    archive_abs = session_dir / archive_rel
    header = block_header(bid, an, at, archive_abs.as_posix())
    index = auto_index(items, an.foldable, cfg)
    block = make_block(bid, header, digest, index)
    kept_blocks = [items[i] for i, _ in an.blocks if i < an.cut]
    new_items = kept_blocks + [block] + items[an.cut:]
    bad = verify_items(new_items)
    if bad:
        raise FoldError("refusing to fold: the result would not be a valid conversation: " + "; ".join(bad[:3]))
    archive = render_archive(items, an.foldable, block=bid, session=session_dir.name, at=at,
                             tokens=an.foldable_tokens)
    stats = {"block": bid, "at": at, "items": len(an.foldable), "first": an.foldable[0], "last": an.foldable[-1],
             "chars": an.foldable_chars, "tokens": an.foldable_tokens, "digest_chars": len(digest),
             "index_chars": len(index), "archive": archive_rel, "items_before": len(items),
             "items_after": len(new_items), "classes": count_classes(items, an.foldable)}
    if not dry_run:
        with session_lock(session_dir):
            if load_transcript(path)[1] != items:
                raise FoldError("the transcript changed while folding; nothing was written. Run the fold again.")
            stats["raw"] = write_raw_fold(session_dir, bid, at=at, items=[items[i] for i in an.foldable])
            atomic_write_text(archive_abs, archive)
            ensure_session_title(session_dir)
            write_transcript(path, new_items)
            state = load_state(session_dir)
            state["folds"] = list(state.get("folds") or []) + [stats]
            state["history"] = list(state.get("history") or []) + [{"op": "fold", "block": bid, "at": at}]
            state["gate_streak"] = 0
            state["compact_vetoes"] = 0
            state["gate_since"] = None
            state["last_nudge_tokens"] = 0
            save_state(session_dir, state)
    receipt = fold_receipt(stats, an, dry_run=dry_run, archive_abs=archive_abs.as_posix(), cfg=cfg,
                           stack_after=[item_chars(it) for it in new_items[:len(kept_blocks) + 1]])
    return FoldResult(block_id=bid, items=new_items, archive_path=archive_abs.as_posix(), receipt=receipt, stats=stats)


def fold_receipt(stats: dict[str, Any], an: Analysis, *, dry_run: bool, archive_abs: str,
                 cfg: dict[str, Any] | None = None, stack_after: list[int] | None = None) -> str:
    classes = ", ".join(f"{v} {k}" for k, v in stats["classes"].items())
    head = "DRY RUN — nothing written. " if dry_run else ""
    n_blocks = len([1 for _, b in an.blocks if b]) + (0 if dry_run else 1)
    text = (
        f"{head}folded {stats['items']} items ({classes}) into block {stats['block']}: "
        f"~{fmt_k(stats['tokens'])} tokens of raw context replaced by a {stats['digest_chars']}-char digest"
        f"{' (+ ' + str(stats['index_chars']) + '-char fold index)' if stats.get('index_chars') else ''}. "
        f"Transcript {stats['items_before']} -> {stats['items_after']} items; kept raw: the current exchange "
        f"(items {an.cut}–{an.n - 1} before the fold). Blocks in the stack now: {n_blocks}.\n"
        f"archive: {archive_abs}"
    )
    if stack_after is not None and cfg and not dry_run:
        stack_tokens = est_tokens(sum(stack_after), cfg)
        merge_at = int(cfg.get("merge_hint_tokens") or 0)
        ids = [b for _, b in an.blocks if b] + [stats["block"]]
        if merge_at and stack_tokens >= merge_at and len(ids) >= 3:
            text += (
                f"\nThe block stack is now ~{fmt_k(stack_tokens)} tokens across {len(ids)} blocks. Merge the older "
                f"ones in one more bash call (a digest of those digests, same format):\n"
                f"fh-fold merge {ids[0]}-{ids[-2]} <<'FOLDMERGE'\n<digest of blocks {ids[0]}–{ids[-2]}>\nFOLDMERGE"
            )
    return text


# ---- state and the per-session switch ---------------------------------------------------------------------------- #

def folds_dir(session_dir: Path) -> Path:
    return Path(session_dir) / FOLDS_DIRNAME


def state_path(session_dir: Path) -> Path:
    return folds_dir(session_dir) / STATE_NAME


def load_state(session_dir: Path) -> dict[str, Any]:
    try:
        data = json.loads(state_path(session_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("version", 1)
    data.setdefault("folds", [])
    data.setdefault("merges", [])
    data.setdefault("restores", [])
    data.setdefault("history", [])
    data.setdefault("nudges", 0)
    data.setdefault("last_nudge_tokens", 0)
    data.setdefault("alarms", [])
    return data


def save_state(session_dir: Path, state: dict[str, Any]) -> None:
    atomic_write_text(state_path(session_dir), json.dumps(state, indent=1, ensure_ascii=False) + "\n")


def disabled(session_dir: Path) -> bool:
    """A per-session opt-out: <session>/folds/DISABLED exists (written by `fh-fold disable`)."""
    return (folds_dir(session_dir) / DISABLED_MARKER).exists()


def set_disabled(session_dir: Path, flag: bool, why: str = "") -> None:
    marker = folds_dir(session_dir) / DISABLED_MARKER
    if flag:
        atomic_write_text(marker, (why or "context-fold disabled for this session") + "\n")
    else:
        try:
            marker.unlink()
        except FileNotFoundError:
            pass


# ---- tier 2: merging the block stack ----------------------------------------------------------------------------- #

def parse_block_spec(tokens: Sequence[str]) -> list[str]:
    """['B0001', 'B0002'] or ['B0001-B0003'] or ['B0001..B0003'] -> block ids in order."""
    out: list[str] = []
    for t in tokens:
        for piece in str(t).replace(",", " ").split():
            m = re.fullmatch(r"([BMbm])(\d+)(?:-|\.\.|:)([BMbm])(\d+)", piece)
            if m:
                a, lo, b, hi = m.group(1).upper(), int(m.group(2)), m.group(3).upper(), int(m.group(4))
                if a != b or hi < lo:
                    raise FoldError(f"bad block range: {piece}")
                out.extend(f"{a}{n:04d}" for n in range(lo, hi + 1))
            else:
                out.append(piece.upper())
    seen: set[str] = set()
    res: list[str] = []
    for x in out:
        if not re.fullmatch(r"[BM]\d{4}", x):
            raise FoldError(f"not a block id: {x!r} (expected e.g. B0001)")
        if x not in seen:
            seen.add(x)
            res.append(x)
    return res


def merge_blocks(session_dir: Path, ids: Sequence[str], *, digest: str, cfg: dict[str, Any] | None = None,
                 dry_run: bool = False, force: bool = False, at: str | None = None) -> FoldResult:
    """Tier 2: replace adjacent fold blocks with one block that digests them. Their full text goes to an archive."""
    session_dir = Path(session_dir)
    cfg = cfg or load_config(session_dir)
    path = transcript_path(session_dir)
    _, items = load_transcript(path)
    ids = list(ids)
    if len(ids) < 2:
        raise FoldError("merge needs at least two blocks, e.g. `fh-fold merge B0001-B0003`")
    positions = {block_id(it): i for i, it in enumerate(items) if is_block(it)}
    missing = [b for b in ids if b not in positions]
    if missing:
        raise FoldError(f"no such block in the transcript: {', '.join(missing)} (blocks: {', '.join(positions) or 'none'})")
    pos = sorted(positions[b] for b in ids)
    if pos != list(range(pos[0], pos[0] + len(pos))):
        raise FoldError("only adjacent blocks can be merged (a fold block must sit directly under the next): "
                        f"ids {', '.join(ids)} are at items {pos}")
    merged_items = [items[i] for i in pos]
    chars = sum(item_chars(it) for it in merged_items)
    tokens = est_tokens(chars, cfg)
    digest = check_digest(digest, cfg, None, force)
    at = at or utcnow()
    mid = next_merge_id(session_dir, items)
    archive_rel = f"{FOLDS_DIRNAME}/{mid}.md"
    archive_abs = session_dir / archive_rel
    lines = [f"# Context Fold merge archive {mid} · session {session_dir.name} · {at}",
             f"# full text of the {len(merged_items)} merged blocks ({', '.join(ids)})", ""]
    for b, it in zip(ids, merged_items):
        lines.append(f"{_BAR} block {b} {_BAR}")
        lines.extend(item_text(it).splitlines())
        lines.append("")
    archive = "".join(f"{n:06d}| {line}\n" for n, line in enumerate(lines, 1))
    header = (f"[fold block {mid}] merged {len(ids)} blocks ({', '.join(ids)}) · ~{fmt_k(tokens)} tokens est. · {at} · "
              f"archive: {archive_abs.as_posix()}")
    index = merge_index(merged_items) if cfg.get("auto_index", True) else ""
    block = make_block(mid, header, digest, index)
    new_items = items[:pos[0]] + [block] + items[pos[-1] + 1:]
    bad = verify_items(new_items)
    if bad:
        raise FoldError("refusing to merge: the result would not be a valid conversation: " + "; ".join(bad[:3]))
    stats = {"block": mid, "at": at, "merged": ids, "items": len(ids), "chars": chars, "tokens": tokens,
             "digest_chars": len(digest), "index_chars": len(index), "archive": archive_rel,
             "items_before": len(items), "items_after": len(new_items)}
    if not dry_run:
        with session_lock(session_dir):
            if load_transcript(path)[1] != items:
                raise FoldError("the transcript changed while merging; nothing was written. Run the merge again.")
            stats["raw"] = write_raw_merge(session_dir, mid, at=at, ids=ids, blocks=merged_items)
            atomic_write_text(archive_abs, archive)
            ensure_session_title(session_dir)
            write_transcript(path, new_items)
            state = load_state(session_dir)
            state["merges"] = list(state.get("merges") or []) + [stats]
            state["history"] = list(state.get("history") or []) + [{"op": "merge", "block": mid, "at": at}]
            state["gate_streak"] = 0
            state["compact_vetoes"] = 0
            state["gate_since"] = None
            save_state(session_dir, state)
    receipt = (f"{'DRY RUN — nothing written. ' if dry_run else ''}merged blocks {', '.join(ids)} into {mid}: "
               f"~{fmt_k(tokens)} tokens of digests replaced by a {len(digest)}-char digest. "
               f"Transcript {len(items)} -> {len(new_items)} items. Note: the stack was rewritten, so the prefix "
               f"cache re-reads from the merge onward once.\narchive: {archive_abs.as_posix()}")
    return FoldResult(block_id=mid, items=new_items, archive_path=archive_abs.as_posix(), receipt=receipt, stats=stats)


# ---- restore and undo ------------------------------------------------------------------------------------------- #

@dataclass
class RestoreResult:
    block_id: str
    items: list[dict[str, Any]]
    expanded: list[str]
    receipt: str
    stats: dict[str, Any]


def _read_raw(session_dir: Path, bid: str) -> dict[str, Any]:
    path = raw_path(session_dir, bid)
    if not path.exists():
        raise FoldError(f"block {bid} has no raw copy (folds/{bid}.json): it was folded by an older fh-fold, so it "
                        f"cannot be restored automatically. Its full text is in {FOLDS_DIRNAME}/{bid}.md and "
                        f"`fh-fold show {bid}` prints the block.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FoldError(f"the raw copy folds/{bid}.json is unreadable ({exc}); nothing was written.")
    if not isinstance(data, dict) or not isinstance(data.get("items", data.get("blocks")), list):
        raise FoldError(f"the raw copy folds/{bid}.json is not in the expected shape; nothing was written.")
    return data


def _parts_for(session_dir: Path, bid: str) -> list[dict[str, Any]]:
    """The transcript items a block expands back into: raw items for a fold, the merged block items for a merge."""
    data = _read_raw(session_dir, bid)
    kind = data.get("kind")
    parts = data.get("blocks") if kind == "merge" else data.get("items")
    if not isinstance(parts, list) or not parts or not all(isinstance(x, dict) for x in parts):
        raise FoldError(f"the raw copy folds/{bid}.json holds no items; nothing was written.")
    return list(parts)


def _raw_block_ids(session_dir: Path, bid: str) -> list[str]:
    data = _read_raw(session_dir, bid)
    if data.get("kind") != "merge":
        return []
    return [block_id(b) for b in data.get("blocks") or [] if is_block(b)]


def _contains(session_dir: Path, root_bid: str, target: str, seen: set[str] | None = None) -> bool:
    """True when the raw copy of merge root_bid directly or transitively holds block target."""
    seen = set() if seen is None else seen
    if root_bid in seen:
        return False
    seen.add(root_bid)
    try:
        kids = _raw_block_ids(session_dir, root_bid)
    except FoldError:
        return False
    if target in kids:
        return True
    return any(_contains(session_dir, k, target, seen) for k in kids if k.startswith("M"))


def _expand_one(session_dir: Path, items: list[dict[str, Any]], bid: str) -> list[dict[str, Any]]:
    pos = next((i for i, it in enumerate(items) if is_block(it) and block_id(it) == bid), None)
    if pos is None:
        raise FoldError(f"no such block in the transcript: {bid}")
    parts = _parts_for(session_dir, bid)
    return items[:pos] + parts + items[pos + 1:]


def _restore_plan(session_dir: Path, items: list[dict[str, Any]], bid: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Compute (new_items, expanded) that put block bid's raw content back. A merge holding bid is expanded first."""
    expanded: list[str] = []
    cur = list(items)
    while True:
        ids = [block_id(it) for it in cur if is_block(it)]
        if bid in ids:
            break
        holder = next((it for it in cur if is_block(it) and block_id(it).startswith("M")
                       and _contains(session_dir, block_id(it), bid)), None)
        if holder is None:
            raise FoldError(f"no such block in the transcript: {bid} (blocks: {', '.join(ids) or 'none'}). "
                            "It may already have been restored or merged away.")
        cur = _expand_one(session_dir, cur, block_id(holder))
        expanded.append(block_id(holder))
    cur = _expand_one(session_dir, cur, bid)
    expanded.append(bid)
    bad = verify_items(cur)
    if bad:
        raise FoldError("refusing to restore: the result would not be a valid conversation: " + "; ".join(bad[:3]))
    return cur, expanded


def restore_block(session_dir: Path, block: str, *, dry_run: bool = False,
                  at: str | None = None) -> RestoreResult:
    """Put the raw content of a fold block (or the merged blocks of a merge block) back in place of the block."""
    session_dir = Path(session_dir)
    bid = (block if isinstance(block, str) else block_id(block)).strip().upper()
    at = at or utcnow()
    path = transcript_path(session_dir)
    if dry_run:
        _, items = load_transcript(path)
        new_items, expanded = _restore_plan(session_dir, items, bid)
    else:
        with session_lock(session_dir):
            _, items = load_transcript(path)
            new_items, expanded = _restore_plan(session_dir, items, bid)
            entry = {"block": bid, "at": at, "expanded": expanded, "items_before": len(items),
                     "items_after": len(new_items)}
            write_transcript(path, new_items)
            state = load_state(session_dir)
            state["restores"] = list(state.get("restores") or []) + [entry]
            state["history"] = list(state.get("history") or []) + [
                {"op": "restore", "block": bid, "at": at, "expanded": expanded}]
            save_state(session_dir, state)
    head = "DRY RUN — nothing written. " if dry_run else ""
    via = f" (expanded {', '.join(expanded[:-1])} first)" if len(expanded) > 1 else ""
    rest = expanded[-1]
    parts = _parts_for(session_dir, rest) if not dry_run or raw_path(session_dir, rest).exists() else []
    kind = "raw items" if len(expanded) == 1 and rest.startswith("B") else "items"
    receipt = (f"{head}restored {rest}{via}: {len(parts)} {kind} put back in place of the block. "
               f"Transcript {len(items)} -> {len(new_items)} items.")
    stats = {"block": bid, "at": at, "expanded": expanded, "items_before": len(items),
             "items_after": len(new_items)}
    return RestoreResult(block_id=bid, items=new_items, expanded=expanded, receipt=receipt, stats=stats)


def undo_candidate(session_dir: Path, items: list[dict[str, Any]]) -> str | None:
    """The block id `fh-fold undo` would restore: the last fold/merge in history still in the transcript with a
    raw copy, else the last block in the transcript that has a raw copy."""
    state = load_state(session_dir)
    present = [block_id(it) for it in items if is_block(it)]
    for h in reversed(state.get("history") or []):
        if h.get("op") in ("fold", "merge") and h.get("block") in present and raw_path(session_dir, h["block"]).exists():
            return h["block"]
    for bid in reversed(present):
        if raw_path(session_dir, bid).exists():
            return bid
    return None


def undo_last(session_dir: Path, *, dry_run: bool = False, at: str | None = None) -> RestoreResult:
    """Undo the most recent fold (or merge) step by restoring the block it produced."""
    session_dir = Path(session_dir)
    _, items = load_transcript(transcript_path(session_dir))
    bid = undo_candidate(session_dir, items)
    if bid is None:
        raise FoldError("nothing to undo: no block in this session has a raw copy to restore "
                        "(pre-0.6 folds cannot be undone; their text is in folds/<block>.md and `fh-fold show <block>`).")
    res = restore_block(session_dir, bid, dry_run=dry_run, at=at)
    res.receipt = res.receipt.replace("restored ", "undid the last fold step — restored ", 1) if not res.receipt.startswith("DRY RUN") else res.receipt.replace("restored ", "undo would restore ", 1)
    return res


# ---- the nudge and the gate ------------------------------------------------------------------------------------ #

HARNESS_CTX_RE = re.compile(r"turn .*?context ([0-9,]+) / ([0-9,]+) tokens")


def _age_seconds(ts: Any) -> float | None:
    """Seconds since an ISO-8601 UTC timestamp written by utcnow(), or None when it is missing or unreadable."""
    if not ts or not isinstance(ts, str):
        return None
    try:
        then = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - then).total_seconds()


def session_window(session_dir: Path | None, cfg: dict[str, Any]) -> int:
    """The model's context window in tokens: cfg context_window, else the session config.json value, else 0."""
    try:
        win = int(cfg.get("context_window") or 0)
    except (TypeError, ValueError):
        win = 0
    if win > 0 or session_dir is None:
        return max(win, 0)
    try:
        data = json.loads((Path(session_dir) / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    if not isinstance(data, dict):
        return 0
    md = data.get("model_defaults")
    for c in (data.get("context_window"), md.get("context_window") if isinstance(md, dict) else None):
        try:
            c = int(c or 0)
        except (TypeError, ValueError):
            c = 0
        if c > 0:
            return c
    return 0


def context_usage(items: Sequence[dict[str, Any]], an: Analysis, cfg: dict[str, Any],
                  session_dir: Path | None = None) -> tuple[int, int]:
    """(used, window) tokens for the proactive trigger. used is the harness's own last context note while that
    note is newer than the newest fold block (it counts the system prompt and tools, so it is more accurate than
    our estimate); otherwise it is the estimate of the whole transcript."""
    window = session_window(session_dir, cfg)
    used = 0
    last_note = -1
    last_block = -1
    for i, it in enumerate(items):
        if is_block(it):
            last_block = i
        elif is_note(it) and isinstance(it.get("content"), str):
            m = HARNESS_CTX_RE.search(it["content"])
            if m:
                try:
                    used = int(m.group(1).replace(",", ""))
                    window = window or int(m.group(2).replace(",", ""))
                    last_note = i
                except ValueError:
                    pass
    if last_note < 0 or last_block > last_note:
        used = an.total_tokens
    return used, window


def fold_due(an: Analysis, cfg: dict[str, Any], used: int = 0, window: int = 0) -> str | None:
    """Why a fold is due now, or None: over the fold budget; the context is over the proactive limit
    (proactive_pct of the window); or the foldable span is over the proactive fold cap (proactive_cap_pct of the
    window, never more than the budget)."""
    if not cfg.get("enabled", True) or an.cut is None or not an.foldable:
        return None
    toks = an.foldable_tokens
    budget = int(cfg.get("budget_tokens") or 0)
    if budget and toks >= budget:
        return f"over the fold budget ({fmt_k(budget)})"
    if toks < int(cfg.get("min_fold_tokens") or 0) or window <= 0:
        return None
    try:
        pct = float(cfg.get("proactive_pct") or 0)
        cap_pct = float(cfg.get("proactive_cap_pct") or 0)
    except (TypeError, ValueError):
        return None
    if pct and used >= window * pct / 100.0:
        share = int(round(100.0 * used / window))
        return f"over the proactive limit: the context is {share}% full ({fmt_k(used)} of {fmt_k(window)} tokens)"
    if cap_pct:
        cap = window * cap_pct / 100.0
        if budget:
            cap = min(cap, float(budget))
        if toks >= cap:
            return f"over the proactive fold cap ({fmt_k(toks)} of a {fmt_k(window)} token window)"
    return None


def fold_due_for(session_dir: Path | None, items: Sequence[dict[str, Any]] | None,
                 an: Analysis, cfg: dict[str, Any]) -> str | None:
    """fold_due() with the harness's reported context usage when a transcript is at hand."""
    if not cfg.get("enabled", True) or an.cut is None or not an.foldable:
        return None
    used, window = context_usage(items, an, cfg, session_dir) if items is not None else (0, 0)
    return fold_due(an, cfg, used, window)


def nudge_due(an: Analysis, cfg: dict[str, Any], state: dict[str, Any], reason: str | None = None) -> bool:
    """True when a [fold] notice should be appended now: a fold is due and the span grew since the last notice,
    or the block stack is over its merge budget and that merge has not been announced yet."""
    if not cfg.get("enabled", True):
        return False
    if reason is None:
        reason = fold_due_for(None, None, an, cfg)
    if reason:
        toks = an.foldable_tokens
        last = int(state.get("last_nudge_tokens") or 0)
        if not last or toks >= last * float(cfg.get("remind_growth") or 1.2):
            return True
    mids = merge_due(an, cfg)
    return bool(mids) and state.get("last_merge_nudge") != ",".join(mids)


def _span_spec(first: int, last: int) -> str:
    return (f"a 300–900 word digest of transcript items {first}–{last}: goals & requests, decisions, work done with "
            f"exact paths/ids/numbers, open threads")


def _merge_hint(an: Analysis, cfg: dict[str, Any], bid: str, extra_tokens: int = 2500) -> str:
    merge_at = int(cfg.get("merge_hint_tokens") or 0)
    if not merge_at or not an.blocks or (an.stack_tokens + extra_tokens) < merge_at:
        return ""
    ids = [b for _, b in an.blocks if b] + [bid]
    if len(ids) < 3:
        return ""
    return (f"\nThe block stack is ~{fmt_k(an.stack_tokens)} tokens across {len(ids) - 1} blocks: after the fold receipt, "
            f"merge the older blocks in the same reply with a second bash call: fh-fold merge {_merge_spec(ids[:-1])} "
            f"<<'FOLDMERGE' ... FOLDMERGE (a digest of those digests, same format).")


def nudge_text(session_dir: Path, an: Analysis, cfg: dict[str, Any], state: dict[str, Any], reason: str = "") -> str:
    """The end-of-turn notice: appended to the transcript when a turn ends with a fold due. The model reads it at the
    end of the conversation (the position it acts on) and folds before starting the next request."""
    first, last = an.foldable[0], an.foldable[-1]
    budget = int(cfg.get("budget_tokens") or 0)
    bid = next_fold_id(session_dir, None, an)
    archive_rel = f"{FOLDS_DIRNAME}/{bid}.md"
    why = reason or f"over the fold budget ({fmt_k(budget)})"
    return (
        f"[fold] REQUIRED NOW — do this before anything else. Your context holds ~{fmt_k(an.foldable_tokens)} tokens of "
        f"finished turns (transcript items {first}–{last}) that are {why} and must be "
        f"folded. Your very next tool call must be exactly this bash command (one call):\n"
        f"\n"
        f"fh-fold apply <<'FOLDDIGEST'\n"
        f"<{_span_spec(first, last)}>\n"
        f"FOLDDIGEST\n"
        f"\n"
        f"fh-fold first archives those items to {archive_rel} (line-numbered plain text, searchable with grep and "
        f"readable with sed) and then replaces them in the transcript with your digest as block {bid} — nothing is "
        f"lost. fh-fold appends its own factual fold index under your digest (user requests verbatim, commands, "
        f"paths, tool errors), so put decisions, results, numbers, ids and open threads in yours; never send an "
        f"empty digest.{_checklist_block(fold_checklist(session_dir, an))}After its receipt, carry on "
        f"with the user's request.{_merge_hint(an, cfg, bid)}"
    )


def gate_text(session_dir: Path, an: Analysis, cfg: dict[str, Any], state: dict[str, Any], reason: str = "") -> str:
    """The pre_bash refusal: short enough for the harness's 1000-char hook reason. It is the tool result the model
    reads right after its blocked command, the position it acts on."""
    first, last = an.foldable[0], an.foldable[-1]
    bid = next_fold_id(session_dir, None, an)
    why = reason or f"over the fold budget ({fmt_k(int(cfg.get('budget_tokens') or 0))})"
    return (
        f"context fold due: your command was NOT run. ~{fmt_k(an.foldable_tokens)} tokens of finished turns "
        f"(transcript items {first}–{last}) are {why} and must be folded first. Your very next tool "
        f"call must be this bash command (one call):\n"
        f"\n"
        f"fh-fold apply <<'FOLDDIGEST'\n"
        f"<{_span_spec(first, last)}>\n"
        f"FOLDDIGEST\n"
        f"\n"
        f"fh-fold archives those items to {FOLDS_DIRNAME}/{bid}.md (searchable) and replaces them with your digest as "
        f"block {bid} (plus a factual fold index fh-fold writes under it).{_gate_facts(session_dir, an)} After its "
        f"receipt, re-run the blocked command."
    )


def merge_due(an: Analysis, cfg: dict[str, Any]) -> list[str] | None:
    """The block ids to merge when the digest stack is over its budget (all but the newest), else None."""
    if not cfg.get("enabled", True):
        return None
    merge_at = int(cfg.get("merge_hint_tokens") or 0)
    ids = [b for _, b in an.blocks if b]
    if not merge_at or len(ids) < 3 or an.stack_tokens < merge_at:
        return None
    return ids[:-1]


def _next_merge_id(an: Analysis) -> str:
    nums = [int(b[1:]) for _, b in an.blocks if b.startswith("M")]
    return f"M{(max(nums) + 1) if nums else 1:04d}"


def _merge_spec(ids: Sequence[str]) -> str:
    """'B0001-B0003' when ids are one contiguous run of the same letter, else an explicit list."""
    nums = [int(i[1:]) for i in ids]
    if len({i[0] for i in ids}) == 1 and nums == list(range(nums[0], nums[0] + len(ids))):
        return f"{ids[0]}-{ids[-1]}"
    return " ".join(ids)


def merge_text(session_dir: Path, an: Analysis, cfg: dict[str, Any], ids: Sequence[str], *, blocked: bool) -> str:
    """The merge directive: a pre_bash refusal (blocked) or an end-of-turn [fold] notice."""
    mid = _next_merge_id(an)
    archive_rel = f"{FOLDS_DIRNAME}/{mid}.md"
    merge_at = fmt_k(int(cfg.get("merge_hint_tokens") or 0))
    cmd = (
        f"fh-fold merge {_merge_spec(list(ids))} <<'FOLDMERGE'\n"
        f"<a digest of fold blocks {', '.join(ids)}: carry over every fact, decision, path, id, number and open "
        f"thread; same format as a fold digest>\n"
        "FOLDMERGE"
    )
    if blocked:
        head = (f"context fold merge due: your command was NOT run. The digest stack is ~{fmt_k(an.stack_tokens)} "
                f"tokens across {len(an.blocks)} blocks (over the {merge_at} merge budget) and must be compacted first. "
                f"Your very next tool call must be this bash command (one call):\n\n")
        tail = (f"fh-fold archives those digests to {archive_rel} and replaces them with your digest as block {mid}. "
                f"After its receipt, re-run the blocked command.")
    else:
        head = (f"[fold] MERGE REQUIRED NOW — do this before anything else. The digest stack is ~{fmt_k(an.stack_tokens)} "
                f"tokens across {len(an.blocks)} blocks (over the {merge_at} merge budget) and must be compacted. Your "
                f"very next tool call must be this bash command (one call):\n\n")
        tail = (f"fh-fold archives those digests to {archive_rel} and replaces them with your digest as block {mid} — "
                f"nothing is lost. After its receipt, carry on with the user's request.")
    return f"{head}{cmd}\n\n{tail}"


FOLD_CMD_RE = re.compile(r"^\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*(?:\./)?fh-fold\b")


def is_fold_command(command: str, cfg: dict[str, Any] | None = None) -> bool:
    """A command that may run even when a fold is due: fh-fold itself (it is what applies the fold) or one that
    matches a configured gate_allow regex (re.search). An invalid regex is ignored."""
    if FOLD_CMD_RE.match(command or ""):
        return True
    for pat in (cfg or {}).get("gate_allow") or []:
        try:
            if re.search(str(pat), command or ""):
                return True
        except re.error:
            continue
    return False


def gate_decision(session_dir: Path, command: str, *, cfg: dict[str, Any] | None = None) -> str | None:
    """The pre_bash decision: the refusal text when the command must be blocked (fold first, else merge), else None.
    Hardened: FH_FOLD_GATE=0 is a kill switch; gate_allow regexes pass; a gate older than gate_ttl_s expires
    (one command is let through, then the gate re-arms); gate_max_blocks is the safety valve."""
    session_dir = Path(session_dir)
    cfg = cfg or load_config(session_dir)
    if not cfg.get("enabled", True) or disabled(session_dir) or is_fold_command(command, cfg):
        return None
    if os.environ.get("FH_FOLD_GATE", "").strip().lower() in ("0", "off", "false", "no"):
        return None
    path = transcript_path(session_dir)
    budget = int(cfg.get("budget_tokens") or 0)
    merge_at = int(cfg.get("merge_hint_tokens") or 0) or 10 ** 9
    min_fold = int(cfg.get("min_fold_tokens") or 0) or 10 ** 9
    try:
        if path.stat().st_size < min(budget, merge_at, min_fold) * float(cfg.get("chars_per_token") or 4.0):
            return None                      # far too small to be over any budget: no need to parse it
    except OSError:
        return None
    try:
        _, items = load_transcript(path)
    except (OSError, FoldError, ValueError):
        return None
    an = analyze(items, cfg)
    reason = fold_due_for(session_dir, items, an, cfg)
    fold_ready = bool(reason)
    merge_ids = None if fold_ready else merge_due(an, cfg)
    if not fold_ready and not merge_ids:
        return None
    state = load_state(session_dir)
    ttl = int(cfg.get("gate_ttl_s") or 0)
    since = state.get("gate_since")
    age = _age_seconds(since)
    if ttl and since and age is not None and age > ttl:
        state["gate_bypass"] = int(state.get("gate_bypass") or 0) + 1       # expired: let one command run
        state["gate_streak"] = 0
        state["gate_since"] = None
        state["last_gate_bypass_at"] = utcnow()
        _alarm(state, "gate_bypass", f"ttl expired after {int(age)}s: one command let through")
        try:
            save_state(session_dir, state)
        except OSError:
            pass
        return None
    cap = int(cfg.get("gate_max_blocks") or 0)
    if cap and int(state.get("gate_streak") or 0) >= cap:
        state["gate_bypass"] = int(state.get("gate_bypass") or 0) + 1       # safety valve: never lock the model out
        state["gate_streak"] = 0
        state["gate_since"] = None
        state["last_gate_bypass_at"] = utcnow()
        _alarm(state, "gate_bypass", f"cap reached after {cap} gate blocks: one command let through")
        try:
            save_state(session_dir, state)
        except OSError:
            pass
        return None
    if not state.get("gate_streak"):
        state["gate_since"] = utcnow()
    state["gate_blocks"] = int(state.get("gate_blocks") or 0) + 1
    state["gate_streak"] = int(state.get("gate_streak") or 0) + 1
    state["last_gate_at"] = utcnow()
    _alarm(state, "gate", reason or f"merge due: {', '.join(merge_ids or [])}")
    try:
        save_state(session_dir, state)
    except OSError:
        pass
    if fold_ready:
        return gate_text(session_dir, an, cfg, state, reason or "")
    return merge_text(session_dir, an, cfg, merge_ids or [], blocked=True)


def compaction_text(session_dir: Path, an: Analysis, cfg: dict[str, Any], state: dict[str, Any], reason: str = "") -> str:
    """The note the harness appends when it defers a compaction to Context Fold (the before_compaction hook)."""
    first, last = an.foldable[0], an.foldable[-1]
    bid = next_fold_id(session_dir, None, an)
    why = reason or f"over the fold budget ({fmt_k(int(cfg.get('budget_tokens') or 0))})"
    return (
        f"[harness] context compaction was deferred: Context Fold handles this session's context. "
        f"~{fmt_k(an.foldable_tokens)} tokens of finished turns (transcript items {first}–{last}) are {why} "
        f"and must be folded. Your very next tool call must be this bash command (one call):\n\n"
        f"fh-fold apply <<'FOLDDIGEST'\n"
        f"<{_span_spec(first, last)}>\n"
        f"FOLDDIGEST\n\n"
        f"fh-fold archives those items to {FOLDS_DIRNAME}/{bid}.md (searchable) and replaces them with your digest as "
        f"block {bid} (plus a factual fold index fh-fold writes under it).{_gate_facts(session_dir, an)} After its receipt, carry on with the "
        f"user's request."
    )


def compaction_decision(session_dir: Path, *, cfg: dict[str, Any] | None = None) -> str | None:
    """The before_compaction decision: the note to append (which vetoes this compaction) when Context Fold can take
    over, else None so the harness compacts as it always did."""
    session_dir = Path(session_dir)
    cfg = cfg or load_config(session_dir)
    if not cfg.get("enabled", True) or disabled(session_dir):
        return None
    try:
        _, items = load_transcript(transcript_path(session_dir))
    except (OSError, FoldError, ValueError):
        return None
    an = analyze(items, cfg)
    if an.cut is None or not an.foldable or an.foldable_tokens < int(cfg.get("min_fold_tokens") or 0):
        return None                      # nothing worth folding: let compaction do its job
    reason = fold_due_for(session_dir, items, an, cfg) or ""
    state = load_state(session_dir)
    cap = int(cfg.get("compact_veto_max") or 0)
    if cap and int(state.get("compact_vetoes") or 0) >= cap:
        return None                      # the model did not fold: stop deferring, compaction is the safety net again
    state["compact_vetoes"] = int(state.get("compact_vetoes") or 0) + 1
    state["last_compact_veto_at"] = utcnow()
    _alarm(state, "compact_defer", reason or f"{fmt_k(an.foldable_tokens)} tokens foldable")
    try:
        save_state(session_dir, state)
    except OSError:
        pass
    return compaction_text(session_dir, an, cfg, state, reason)


def maybe_nudge(session_dir: Path, *, cfg: dict[str, Any] | None = None, event: str = "") -> str | None:
    """post_turn / on_session_start: append one [fold] notice to transcript.json when a fold or merge is due."""
    session_dir = Path(session_dir)
    cfg = cfg or load_config(session_dir)
    if disabled(session_dir):
        return None
    path = transcript_path(session_dir)
    try:
        _, items = load_transcript(path)
    except (OSError, FoldError, ValueError):
        return None
    if not items:
        return None
    an = analyze(items, cfg)
    state = load_state(session_dir)
    reason = fold_due_for(session_dir, items, an, cfg)
    last = int(state.get("last_nudge_tokens") or 0)
    fold_ready = bool(reason) and (not last or an.foldable_tokens >= last * float(cfg.get("remind_growth") or 1.2))
    mids = merge_due(an, cfg)
    merge_ready = bool(mids) and state.get("last_merge_nudge") != ",".join(mids or [])
    if fold_ready:
        text = nudge_text(session_dir, an, cfg, state, reason or "")
        state["last_nudge_tokens"] = an.foldable_tokens
        _alarm(state, "nudge", reason or "")
    elif merge_ready:
        text = merge_text(session_dir, an, cfg, mids or [], blocked=False)
        state["last_merge_nudge"] = ",".join(mids or [])
        _alarm(state, "merge_nudge", ",".join(mids or []))
    else:
        return None
    write_transcript(path, list(items) + [{"role": "user", "content": text}])
    state["nudges"] = int(state.get("nudges") or 0) + 1
    state["last_nudge_at"] = utcnow()
    state["last_nudge_event"] = event or None
    save_state(session_dir, state)
    return text



# ---- recall, verify and alarms (0.8.0) -------------------------------------------------------------------------- #

ALARMS_MAX = 100
_ARCHIVE_LINE_RE = re.compile("^([0-9]{6,})[|] ?(.*)$")
_BAR_PLAIN = "════════"


def _alarm(state: dict[str, Any], kind: str, detail: str = "") -> None:
    """Record one fold event (gate block, bypass, nudge, deferred compaction) in state['alarms']."""
    alarms = list(state.get("alarms") or [])
    alarms.append({"at": utcnow(), "kind": kind, "detail": str(detail)[:160]})
    state["alarms"] = alarms[-ALARMS_MAX:]


def alarms_summary(state: dict[str, Any], limit: int = 8) -> dict[str, Any]:
    alarms = list(state.get("alarms") or [])
    by_kind: dict[str, int] = {}
    for a in alarms:
        k = str(a.get("kind") or "?")
        by_kind[k] = by_kind.get(k, 0) + 1
    return {"total": len(alarms), "by_kind": by_kind, "recent": alarms[-limit:],
            "last": alarms[-1] if alarms else None}


def _plain_line(raw: str) -> str:
    m = _ARCHIVE_LINE_RE.match(raw)
    return m.group(2) if m else raw


def _compile_search(pattern: str, regex: bool, ignore_case: bool) -> re.Pattern[str]:
    flags = re.IGNORECASE if ignore_case else 0
    if regex:
        try:
            return re.compile(pattern, flags)
        except re.error as exc:
            raise FoldError(f"invalid regex {pattern!r}: {exc}") from None
    return re.compile(re.escape(pattern), flags)


def find_in_session(session_dir: Path, pattern: str, *, regex: bool = False, ignore_case: bool = True,
                    limit: int = 40, context: int = 0) -> dict[str, Any]:
    """Search every archive under folds/ (line numbers + item label) and every block digest in the transcript."""
    session_dir = Path(session_dir)
    if not pattern:
        raise FoldError("find needs a pattern, e.g. `fh-fold find B0017` or `fh-fold find --regex gate_[a-z]+`")
    rx = _compile_search(pattern, regex, ignore_case)
    limit = max(1, int(limit or 40))
    context = max(0, int(context or 0))
    hits: list[dict[str, Any]] = []
    archives = 0
    truncated = False
    fdir = folds_dir(session_dir)
    files = sorted(fdir.glob("*.md")) if fdir.is_dir() else []
    for fp in files:
        try:
            lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        archives += 1
        item_label = ""
        for n, raw in enumerate(lines, 1):
            text = _plain_line(raw)
            if text.startswith(_BAR_PLAIN + " item "):
                item_label = text.strip(_BAR_PLAIN + " ")
            if not rx.search(text):
                continue
            if len(hits) >= limit:
                truncated = True
                break
            entry: dict[str, Any] = {"source": "archive", "block": fp.stem, "file": f"{FOLDS_DIRNAME}/{fp.name}",
                                     "line": n, "text": text}
            if item_label:
                entry["item"] = item_label
            if context:
                entry["before"] = [{"line": j, "text": _plain_line(lines[j - 1])}
                                   for j in range(max(1, n - context), n)]
                entry["after"] = [{"line": j, "text": _plain_line(lines[j - 1])}
                                  for j in range(n + 1, min(len(lines), n + context) + 1)]
            hits.append(entry)
        if truncated:
            break
    blocks = 0
    if not truncated:
        try:
            _, items = load_transcript(transcript_path(session_dir))
        except (OSError, FoldError, ValueError):
            items = []
        for it in items:
            if not is_block(it):
                continue
            blocks += 1
            bid = block_id(it) or "?"
            for n, line in enumerate(item_text(it).splitlines(), 1):
                if not rx.search(line):
                    continue
                if len(hits) >= limit:
                    truncated = True
                    break
                hits.append({"source": "digest", "block": bid, "file": "transcript.json", "line": n, "text": line})
            if truncated:
                break
    return {"pattern": pattern, "regex": bool(regex), "ignore_case": bool(ignore_case), "hits": hits,
            "truncated": truncated, "archives": archives, "blocks": blocks, "limit": limit}


def _short(text: str, width: int = 240) -> str:
    return text if len(text) <= width else text[:width - 1] + "…"


def find_text(res: dict[str, Any]) -> str:
    hits = res.get("hits") or []
    if not hits:
        return (f"fh-fold find: no match for {res.get('pattern')!r} in {res.get('archives')} archive(s) or "
                f"{res.get('blocks')} block digest(s)")
    out = [f"fh-fold find {res.get('pattern')!r}: {len(hits)} hit(s)"
           + (" (limit reached — narrow the pattern or raise --limit)" if res.get("truncated") else "")
           + f" · searched {res.get('archives')} archive(s), {res.get('blocks')} block digest(s)"]
    for h in hits:
        out.append("")
        if h["source"] == "archive":
            out.append(f"{h['file']}:{h['line']:06d}  [{h['block']}]" + (f"  {h['item']}" if h.get("item") else ""))
        else:
            out.append(f"{h['block']} digest:{h['line']}  (fh-fold show {h['block']} prints the whole block)")
        for c in h.get("before") or []:
            out.append(f"  {c['line']:06d}| {_short(c['text'])}")
        out.append(f"> {h['line']:06d}| {_short(h['text'])}" if h["source"] == "archive" else f"> {_short(h['text'])}")
        for c in h.get("after") or []:
            out.append(f"  {c['line']:06d}| {_short(c['text'])}")
    out.append("")
    out.append("full line: sed -n '<line>p' <session>/folds/<BLOCK>.md · whole block: fh-fold show <BLOCK>")
    return chr(10).join(out)



def _state_block_ids(state: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for f in state.get("folds") or []:
        if isinstance(f, dict) and f.get("block"):
            out[str(f["block"])] = "fold"
    for m in state.get("merges") or []:
        if isinstance(m, dict) and m.get("block"):
            out[str(m["block"])] = "merge"
    return out


_FACT_STOP = frozenset("about after again also been before being between could every first from have into just like make more most much must only other over same should some such than that their them then there these they thing think this those through under until using very want were what when where which while with would your".split())


def _split_block_content(content):
    """(digest, index) of a block: the body after the header line, split at the fold-index marker."""
    lines = (content or "").splitlines()
    body = lines[1:] if lines else []
    cut = next((n for n, ln in enumerate(body) if ln.strip() == INDEX_HEAD), None)
    if cut is None:
        return chr(10).join(body).strip(), ""
    return chr(10).join(body[:cut]).strip(), chr(10).join(body[cut:])


def _fact_needles(text, limit=4):
    out = []
    for w in re.findall("[A-Za-z0-9_][A-Za-z0-9_.-]{4,}", text or ""):
        lw = w.strip("._-").lower()
        if len(lw) >= 5 and lw not in _FACT_STOP and lw not in out:
            out.append(lw)
        if len(out) >= limit:
            break
    if not out:
        for w in re.findall("[A-Za-z0-9]{3,}", text or ""):
            lw = w.lower()
            if lw not in _FACT_STOP and lw not in out:
                out.append(lw)
            if len(out) >= 2:
                break
    return out


def index_fact_checks(index_text):
    """The facts a digest should mention, read back from the fold index: one per user request, per mentioned
    path and per reported tool error, as {kind, label, needles}. A fact counts as present when any needle
    appears in the digest (case-insensitive)."""
    facts = []
    section = None
    for raw in (index_text or "").splitlines():
        s = raw.strip()
        if not s or s == INDEX_HEAD:
            section = None
            continue
        if s.startswith("user requests in this span"):
            section = "requests"
            continue
        if s.startswith("tool calls:") or s.startswith("bash commands:"):
            section = None
            continue
        if s.startswith("paths mentioned:"):
            rest = s[len("paths mentioned:"):].strip()
            plus = rest.rfind("(+")
            if plus > 0 and rest.endswith("more)"):
                rest = rest[:plus].rstrip()
            for item in rest.split(","):
                item = item.strip()
                if not item or item.endswith("\u2026"):
                    continue
                needles = [item.lower()]
                base = item.replace(chr(92), "/").rsplit("/", 1)[-1].lower()
                if base and base != item.lower() and len(base) >= 4:
                    needles.append(base)
                facts.append({"kind": "path", "label": item if len(item) <= 60 else item[:57] + "\u2026",
                              "needles": needles})
            section = None
            continue
        if s.startswith("tool results reporting errors"):
            section = "errors"
            continue
        if s.startswith("blocks merged"):
            section = None
            continue
        if s.startswith("\u00b7"):
            body = s[1:].strip()
            if section == "requests":
                if "more requests are in the archive" in body:
                    continue
                if body.startswith("item "):
                    colon = body.find(":")
                    if colon > 0:
                        body = body[colon + 1:].strip()
                text = body.strip("\u201c\u201d" + chr(34))
                needles = _fact_needles(text)
                if needles:
                    facts.append({"kind": "request", "label": "request \u201c" + _short(text, 48) + "\u201d",
                                  "needles": needles})
            elif section == "errors":
                needles = _fact_needles(body)
                if needles:
                    facts.append({"kind": "error", "label": "error \u201c" + _short(body, 48) + "\u201d",
                                  "needles": needles})
    return facts


def check_index_facts(digest, index_text):
    """{total, present, missing} - how many facts from the fold index the digest mentions."""
    facts = index_fact_checks(index_text)
    low = (digest or "").lower()
    missing = [f["label"] for f in facts if not any(n in low for n in f["needles"])]
    return {"total": len(facts), "present": len(facts) - len(missing), "missing": missing}


def _checklist_block(bullets):
    if not bullets:
        return ""
    return ("\nThe fold index will carry these facts - make sure your digest mentions them:\n"
            + chr(10).join(bullets) + chr(10))


def fold_checklist(session_dir, an, limit=3):
    """The facts the fold index will carry for this fold, as short bullet lines for the directive."""
    try:
        _, items = load_transcript(transcript_path(Path(session_dir)))
    except (OSError, FoldError, ValueError):
        return []
    if not an.foldable:
        return []
    facts = index_facts(items, an.foldable)
    out = []
    for _, text in facts["requests"][:limit]:
        out.append("  \u00b7 request: \u201c" + _short(text, 120) + "\u201d")
    if facts["paths"]:
        shown = facts["paths"][:5]
        out.append("  \u00b7 paths: " + ", ".join(shown)
                   + (f" (+{len(facts['paths']) - len(shown)} more)" if len(facts["paths"]) > len(shown) else ""))
    if facts["bash"]:
        cmds = facts["bash"][:2]
        out.append("  \u00b7 commands: " + "; ".join("\u201c" + _short(c, 70) + "\u201d" for c, _ in cmds)
                   + (f" (+{len(facts['bash']) - len(cmds)} more)" if len(facts["bash"]) > len(cmds) else ""))
    for err in facts["errors"][:2]:
        out.append("  \u00b7 error: \u201c" + _short(err, 100) + "\u201d")
    return out


def fold_fact_line(session_dir, an, width=130):
    """One short line of index facts for the gate refusal (which must stay under the hook's 1000 chars)."""
    try:
        _, items = load_transcript(transcript_path(Path(session_dir)))
    except (OSError, FoldError, ValueError):
        return ""
    if not an.foldable:
        return ""
    facts = index_facts(items, an.foldable)
    bits = []
    if facts["requests"]:
        bits.append("\u201c" + _short(facts["requests"][0][1], 56) + "\u201d")
    if facts["paths"]:
        bits.append("paths " + ", ".join(p.replace(chr(92), "/").rsplit("/", 1)[-1] for p in facts["paths"][:2]))
    if facts["errors"]:
        bits.append("error \u201c" + _short(facts["errors"][0], 36) + "\u201d")
    if not bits:
        return ""
    return _short("Keep in the digest: " + " \u00b7 ".join(bits), width)


def _gate_facts(session_dir, an):
    line = fold_fact_line(session_dir, an)
    return (chr(10) + line) if line else ""


def verify_session(session_dir: Path, cfg: dict[str, Any] | None = None, block: str | None = None) -> dict[str, Any]:
    """Integrity check of the block stack: digest text, archive, raw copy (and whether it restores), state entry,
    and orphan files under folds/. Problems fail the check; warnings do not."""
    session_dir = Path(session_dir)
    cfg = cfg or load_config(session_dir)
    _, items = load_transcript(transcript_path(session_dir))
    state = load_state(session_dir)
    want = block.upper() if block else None
    in_transcript = [(block_id(it) or "?", it) for it in items if is_block(it)]
    known = _state_block_ids(state)
    problems: list[str] = []
    warnings: list[str] = []
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for bid, it in in_transcript:
        seen.add(bid)
        if want and bid != want:
            continue
        p: list[str] = []
        w: list[str] = []
        content = item_text(it)
        digest, index_text = _split_block_content(content)
        if not digest:
            p.append("the block has no digest text")
        elif len(digest) < int(cfg.get("digest_min_chars") or 0):
            w.append(f"digest is only {len(digest)} chars")
        fact_res = check_index_facts(digest, index_text)
        if fact_res["total"] and fact_res["missing"]:
            shown = "; ".join(fact_res["missing"][:3])
            more = len(fact_res["missing"]) - 3
            w.append(f"digest does not mention {len(fact_res['missing'])} of {fact_res['total']} index fact(s): "
                     + shown + (f" (+{more} more)" if more > 0 else ""))
        arch = folds_dir(session_dir) / f"{bid}.md"
        if not arch.is_file():
            p.append(f"archive {FOLDS_DIRNAME}/{bid}.md is missing")
        elif arch.stat().st_size == 0:
            p.append(f"archive {FOLDS_DIRNAME}/{bid}.md is empty")
        rawp = raw_path(session_dir, bid)
        kind = known.get(bid)
        restorable = False
        raw_kind = None
        if not rawp.is_file():
            if bid.startswith("B"):
                w.append(f"no raw copy {FOLDS_DIRNAME}/{bid}.json (folded before 0.6.0): restore is not possible")
            else:
                p.append(f"no raw copy {FOLDS_DIRNAME}/{bid}.json")
        else:
            try:
                data = json.loads(rawp.read_text(encoding="utf-8"))
                raw_kind = str(data.get("kind") or "")
                if data.get("block") != bid:
                    p.append(f"raw copy is for block {data.get('block')}, not {bid}")
                if raw_kind == "merge":
                    ids = data.get("ids") or []
                    parts = data.get("blocks") or []
                    if not ids or len(ids) != len(parts) or not all(isinstance(x, dict) for x in parts):
                        p.append("raw copy merge ids/blocks do not line up")
                    else:
                        restorable = True
                else:
                    parts = data.get("items") or []
                    if not parts or not isinstance(parts, list):
                        p.append("raw copy holds no items")
                    else:
                        bad = verify_items(list(parts))
                        if bad:
                            p.append("raw copy is not a valid conversation: " + "; ".join(bad[:2]))
                        else:
                            restorable = True
            except (OSError, ValueError) as exc:
                p.append(f"raw copy is unreadable ({exc})")
        if not kind:
            w.append("not recorded in folds/state.json")
        elif bid.startswith("M") and raw_kind not in (None, "merge"):
            w.append("state says merge but the raw copy is not a merge")
        rows.append({"id": bid, "ok": not p, "problems": p, "warnings": w, "archive": arch.is_file(),
                     "raw": rawp.is_file(), "restorable": restorable, "state": kind, "facts": fact_res})
        problems += [f"{bid}: {x}" for x in p]
        warnings += [f"{bid}: {x}" for x in w]
    fdir = folds_dir(session_dir)
    if fdir.is_dir():
        for fp in sorted(fdir.iterdir()):
            if fp.suffix == ".md" and fp.stem not in seen and fp.stem not in known:
                warnings.append(f"orphan file folds/{fp.name} (not in transcript or state.json)")
            elif (fp.suffix == ".json" and re.fullmatch("[BM][0-9]+", fp.stem)
                  and fp.stem not in seen and fp.stem not in known):
                warnings.append(f"orphan file folds/{fp.name} (not in transcript or state.json)")
    if want and not rows:
        problems.append(f"no such block in the transcript: {want}")
    return {"ok": not problems, "checked": len(rows), "blocks": rows, "problems": problems, "warnings": warnings,
            "session": session_dir.name}


def verify_text(res: dict[str, Any]) -> str:
    head = "fh-fold verify: OK" if res.get("ok") else "fh-fold verify: PROBLEMS FOUND"
    out = [f"{head} · {res.get('checked')} block(s) checked · session {res.get('session') or '?'}"]
    printed: set[str] = set()
    for row in res.get("blocks") or []:
        flags = "  PROBLEM" if not row.get("ok") else ("  warnings" if row.get("warnings") else "")
        fr = row.get("facts") or {}
        fact_txt = (f" · facts {fr.get('present')}/{fr.get('total')}" if fr.get("total") else "")
        out.append(f"  {row['id']}: digest ok · archive {'ok' if row.get('archive') else 'MISSING'} · raw "
                   f"{'ok' if row.get('raw') else 'missing'} · restorable {'yes' if row.get('restorable') else 'no'}"
                   f" · state {row.get('state') or 'none'}{fact_txt}{flags}")
        for x in row.get("problems") or []:
            printed.add(f"{row['id']}: {x}")
            out.append(f"      problem: {x}")
        for x in row.get("warnings") or []:
            printed.add(f"{row['id']}: {x}")
            out.append(f"      warning: {x}")
    for x in res.get("problems") or []:
        if x not in printed:
            out.append(f"  problem: {x}")
    for x in res.get("warnings") or []:
        if x not in printed:
            out.append(f"  warning: {x}")
    return chr(10).join(out)


def block_health(session_dir: Path) -> dict[str, Any]:
    """Cheap panel check (file existence only): every current block has a non-empty archive, and every merge
    has its raw copy. A fold without a raw copy is only a warning in verify (blocks folded before 0.6.0)."""
    session_dir = Path(session_dir)
    try:
        _, items = load_transcript(transcript_path(session_dir))
    except (OSError, FoldError, ValueError):
        return {"ok": True, "problems": []}
    problems: list[str] = []
    for it in items:
        if not is_block(it):
            continue
        bid = block_id(it) or "?"
        arch = folds_dir(session_dir) / f"{bid}.md"
        if not arch.is_file() or arch.stat().st_size == 0:
            problems.append(f"{bid}: archive missing")
        if not raw_path(session_dir, bid).is_file() and bid.startswith("M"):
            problems.append(f"{bid}: merge raw copy missing (cannot restore)")
    return {"ok": not problems, "problems": problems}


# ---- status ------------------------------------------------------------------------------------------------------ #

def _telemetry(session_dir: Path) -> dict[str, Any] | None:
    """What the Fold panel knows about the last fold and the context window, or None (status still works when
    foldweb.py is absent)."""
    try:
        import foldweb
        d = foldweb.panel(Path(session_dir).name, directory=Path(session_dir))
    except Exception:  # noqa: BLE001 - status must not depend on the telemetry module
        return None
    if not d.get("ok"):
        return None
    last = d.get("last_fold") or None
    keys = ("block", "call", "turn", "hit", "baseline_hit", "extra_miss", "extra_cost", "recovered",
            "recovered_calls", "recovered_turns", "recovered_hit", "recovered_overhead", "tail_overhead", "tail_allow")
    return {"context": d.get("context") or {}, "last_fold": ({k: last.get(k) for k in keys} if last else None)}


def _integration() -> dict[str, Any]:
    """Which integration the installed FreeHand files allow: runtime (wrappers, no core edits), patched-file, mixed,
    none. Read from files only; None when corebridge.py is absent."""
    try:
        import corebridge
        return corebridge.integration_static()
    except Exception:  # noqa: BLE001 - status must not depend on the bridge module
        return None


def status_data(session_dir: Path, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    session_dir = Path(session_dir)
    cfg = cfg or load_config(session_dir)
    _, items = load_transcript(transcript_path(session_dir))
    an = analyze(items, cfg)
    state = load_state(session_dir)
    usage = context_usage(items, an, cfg, session_dir)
    due = fold_due_for(session_dir, items, an, cfg)
    return {
        "integration": _integration(),
        "telemetry": _telemetry(session_dir),
        "session": session_dir.name, "dir": session_dir.as_posix(), "enabled": bool(cfg.get("enabled", True)),
        "disabled_marker": disabled(session_dir),
        "items": an.n, "tokens_est": an.total_tokens, "chars": an.total_chars,
        "cut": an.cut, "foldable_items": len(an.foldable), "foldable_span": list(an.span) if an.span else None,
        "foldable_tokens_est": an.foldable_tokens, "foldable_chars": an.foldable_chars,
        "kept_tokens_est": an.kept_tokens,
        "blocks": [{"id": b, "index": i} for i, b in an.blocks], "stack_tokens_est": an.stack_tokens,
        "merge_due": merge_due(an, cfg), "merge_hint_tokens": int(cfg.get("merge_hint_tokens") or 0),
        "budget_tokens": int(cfg.get("budget_tokens") or 0), "fold_due": due,
        "context_used_tokens": usage[0], "context_window_tokens": usage[1],
        "nudge_due": nudge_due(an, cfg, state, due),
        "alarms": alarms_summary(state), "health": block_health(session_dir),
        "next_block": next_fold_id(session_dir, items, an), "can_undo": undo_candidate(session_dir, items),
        "archive_dir": (session_dir / FOLDS_DIRNAME).as_posix(), "state": state,
        "config": cfg,
    }


def status_text(session_dir: Path, cfg: dict[str, Any] | None = None) -> str:
    d = status_data(session_dir, cfg)
    out = [f"context-fold · session {d['session']} · " + ("enabled" if d["enabled"] else "switch OFF in config")
           + (" · MUTED for this session (folds/DISABLED)" if d["disabled_marker"] else "")]
    out.append(f"transcript: {d['items']} items · {d['chars']:,} chars ≈ {fmt_k(d['tokens_est'])} tokens est.")
    if d["cut"] is None:
        out.append("foldable span: none (no user request in the transcript yet)")
    elif not d["foldable_items"]:
        out.append("foldable span: empty (everything before the current request is already fold blocks)")
    else:
        a, b = d["foldable_span"]
        due = "DUE — fold now" if d["nudge_due"] else ("over budget" if d["foldable_tokens_est"] >= d["budget_tokens"]
                                                     else "not due")
        out.append(f"foldable span: items {a}–{b} · ~{fmt_k(d['foldable_tokens_est'])} tokens est. "
                   f"(budget {fmt_k(d['budget_tokens'])}; {due})")
    if d.get("fold_due"):
        out.append(f"fold due now: {d['fold_due']} · context {fmt_k(d.get('context_used_tokens') or 0)} / "
                   f"{fmt_k(d.get('context_window_tokens') or 0)} tokens")
    out.append(f"kept raw: items {d['cut'] if d['cut'] is not None else '-'}–{d['items'] - 1} (the current exchange) · "
               f"~{fmt_k(d['kept_tokens_est'])} tokens est.")
    if d["blocks"]:
        line = ("blocks: " + ", ".join(f"{b['id']}@item{b['index']}" for b in d["blocks"])
                + f" · stack ~{fmt_k(d['stack_tokens_est'])} tokens")
        if d["merge_due"]:
            line += (f" · MERGE DUE (budget {fmt_k(d['merge_hint_tokens'])}): fh-fold merge {_merge_spec(d['merge_due'])}")
        out.append(line)
    else:
        out.append("blocks: none")
    if d.get("can_undo"):
        out.append(f"undo: fh-fold undo restores {d['can_undo']} (raw copy on disk)")
    integ = d.get("integration") or {}
    if integ.get("mode"):
        out.append(f"integration: {integ.get('mode')} · FreeHand {integ.get('freehand') or '?'}"
                   + (f" · patched files: {', '.join(integ.get('patched') or [])}" if integ.get("patched") else "")
                   + ("" if integ.get("mode") in ("runtime", "patched-file") else " · run `fh-fold selftest`"))
    out.append(f"next block: {d['next_block']} · archive dir: {d['archive_dir']}")
    tel = d.get("telemetry") or {}
    last = tel.get("last_fold")
    if last:
        if not last.get("call"):
            rec = "pending (no call recorded after it yet)"
        elif last.get("recovered") is True:
            rec = (f"back after {last.get('recovered_calls')} call(s) / {last.get('recovered_turns')} turn(s) "
                   f"(hit {last.get('recovered_hit')}%, overhead {last.get('recovered_overhead')} <= allow "
                   f"{last.get('tail_allow')})")
        elif last.get("recovered") is False:
            rec = f"not back yet (overhead {last.get('tail_overhead')} > allow {last.get('tail_allow')})"
        else:
            rec = "pending"
        out.append(f"last fold {last.get('block')}: its call hit {last.get('hit')}% vs {last.get('baseline_hit')}% "
                   f"baseline · extra miss {last.get('extra_miss')} tok · +${last.get('extra_cost') or 0:.6f} · {rec}")
    ctx = tel.get("context") or {}
    if ctx.get("window"):
        out.append(f"context window: {fmt_k(ctx.get('used') or 0)} / {fmt_k(ctx.get('window') or 0)} tokens used · "
                   f"{ctx.get('pct_left')}% left")
    alarms = d.get("alarms") or {}
    if alarms.get("total"):
        kinds = ", ".join(f"{v} {k}" for k, v in (alarms.get("by_kind") or {}).items())
        last_alarm = alarms.get("last") or {}
        out.append(f"alarms: {alarms.get('total')} ({kinds}) · last {last_alarm.get('at')} "
                   f"{last_alarm.get('kind')}: {last_alarm.get('detail')}")
    health = d.get("health") or {}
    if health.get("problems"):
        out.append("health: " + "; ".join(health["problems"]) + " · run `fh-fold verify`")
    out.append(f"nudges so far: {d['state'].get('nudges', 0)} · folds: {len(d['state'].get('folds') or [])} · "
               f"merges: {len(d['state'].get('merges') or [])} · gate blocks: {d['state'].get('gate_blocks', 0)}"
               + (f" · gate bypasses: {d['state']['gate_bypass']}" if d["state"].get("gate_bypass") else ""))
    return "\n".join(out)
