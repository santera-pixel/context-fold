"""Fold telemetry for the panel under the composer: /api/workbench/fold?session=<id>.

Read-only. Every number comes from what the harness already wrote down: the add-on's folds/state.json (what was
folded, when) and the session journal's model_call rows (tokens in, tokens cached, cost, turn). Nothing here
estimates a cache hit."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import foldlib as fl

BASELINE_CALLS = 5      # calls before a fold that set its "ordinary" cache hit
HISTORY_ROWS = 20
SERIES_CALLS = 60       # calls drawn in the chart
RECOVERY_ALARM_CALLS = 3   # a fold whose cache hit is still down after this many calls raises an alarm
COMPACTION_KEEP_PCT = 10   # estimate: a harness compaction summary keeps ~10% of the compacted text
WARM_HIT = 80.0
COOL_HIT = 30.0


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _ts(iso: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    n = len(s)
    return float(s[n // 2]) if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def calls(session_dir: Path) -> list[dict[str, Any]]:
    """Every model call the session journal recorded, in order: tokens, cache and cost as the provider reported."""
    try:
        lines = (session_dir / "log" / "journal.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("kind") != "model_call":
            continue
        inp = int(row.get("input_tokens") or 0)
        cached = int(row.get("cached_tokens") or 0)
        out.append({"ts": float(row.get("ts") or 0), "turn": int(row.get("turn") or 0), "input": inp,
                    "cached": cached, "output": int(row.get("output_tokens") or 0),
                    "cost": float(row.get("cost_usd") or 0.0),
                    "hit": round(100.0 * cached / inp, 1) if inp > 0 else 0.0})
    return out


def _fold_row(fold: dict[str, Any], rows: list[dict[str, Any]]) -> int | None:
    """Index of the first model call at or after the moment the fold was applied."""
    at = _ts(fold.get("at"))
    if at is None:
        return None
    return next((i for i, r in enumerate(rows) if r["ts"] >= at), None)


def _tail_overhead(rows: list[dict[str, Any]], k: int) -> float:
    """Tokens the previous call already sent that call k did not get from the cache.

    In a steady session this is only the turn note the harness rewrites after every call (~130 tokens); the new
    content of the turn is not part of it. A fold shows up here as one large number, and the cache has recovered
    when the number is back to its ordinary size - whatever the context has shrunk to, a bare hit percentage
    cannot say that: a 15K context with 1K of new content never reads like a 110K one."""
    if k <= 0:
        return 0.0
    return float(max(0, rows[k - 1]["input"] - rows[k]["cached"]))


def fold_stats(fold: dict[str, Any], rows: list[dict[str, Any]], stop: int | None = None) -> dict[str, Any]:
    """One fold against the calls around it: the call that carried the new block, what it hit, what it missed, and
    how many calls and turns passed before the cache hit came back to what it was before the fold.

    `stop` is the index of the next fold's call: recovery is not looked for past it."""
    stats: dict[str, Any] = {
        "block": fold.get("block"), "at": fold.get("at"), "items": fold.get("items"),
        "tokens": fold.get("tokens"), "digest_chars": fold.get("digest_chars"), "archive": fold.get("archive"),
        "call": None, "turn": None, "hit": None, "input": None, "cached": None, "miss": None,
        "baseline_hit": None, "baseline_miss": None, "extra_miss": None, "extra_cost": None,
        "recovered": None, "recovered_calls": None, "recovered_turns": None,
        "recovered_hit": None, "recovered_overhead": None, "tail_overhead": None, "tail_allow": None}
    idx = _fold_row(fold, rows)
    if idx is None:
        return stats                       # folded after the last recorded call
    row = rows[idx]
    before = rows[max(0, idx - BASELINE_CALLS):idx]
    base_hit = _median([r["hit"] for r in before])
    base_miss = _median([float(r["input"] - r["cached"]) for r in before])
    base_cost = _median([r["cost"] for r in before])
    tails = [_tail_overhead(rows, k) for k in range(max(1, idx - BASELINE_CALLS + 1), idx)]
    base_tail = _median(tails) if tails else 0.0
    allow = max(3.0 * base_tail, base_tail + 300.0, 150.0)       # ordinary tail, with room for a longer turn note
    miss = row["input"] - row["cached"]
    stats.update({"call": idx + 1, "turn": row["turn"], "hit": row["hit"], "input": row["input"],
                  "cached": row["cached"], "miss": miss,
                  "baseline_hit": round(base_hit, 1), "baseline_miss": int(round(base_miss)),
                  "extra_miss": int(round(max(0.0, miss - base_miss))),
                  "extra_cost": round(max(0.0, row["cost"] - base_cost), 6),
                  "tail_allow": int(round(allow))})
    end = len(rows) if stop is None else max(idx + 1, min(stop, len(rows)))
    threshold = base_hit - 2.0 if base_hit > 0 else 90.0
    tail_now: float | None = None
    for j in range(idx + 1, end):
        over = _tail_overhead(rows, j)
        tail_now = over
        if over <= allow or rows[j]["hit"] >= threshold:
            stats.update({"recovered": True, "recovered_calls": j - idx,
                          "recovered_turns": rows[j]["turn"] - row["turn"],
                          "recovered_hit": rows[j]["hit"], "recovered_overhead": int(round(over))})
            break
    else:
        stats["recovered"] = False if idx + 1 < len(rows) else None   # None: no call after the fold yet
    stats["tail_overhead"] = None if tail_now is None else int(round(tail_now))
    return stats


def panel(sid: str, directory: Path | None = None) -> dict[str, Any]:
    """Everything the Fold panel draws, for one session. `directory` skips the lookup (tests)."""
    if directory is None and sid:
        try:
            from freehand import session as fh_session
            directory = fh_session.find(sid)
        except Exception:  # noqa: BLE001 - a panel that cannot find the session draws nothing
            directory = None
    if directory is None:
        return {"ok": False, "session": sid, "reason": "no session"}
    directory = Path(directory)
    state = fl.load_state(directory)
    cfg = fl.load_config(directory)
    meta = _read_json(directory / ".state" / "meta.json")
    scfg = _read_json(directory / "config.json")
    rows = calls(directory)
    fold_list = list(state.get("folds") or [])
    fold_at = [_fold_row(f, rows) for f in fold_list]
    folds = [fold_stats(f, rows, stop=next((i for i in fold_at[n + 1:] if i is not None), None))
             for n, f in enumerate(fold_list)]
    merges = list(state.get("merges") or [])
    marks = {f["call"] for f in folds if f.get("call")}
    window = scfg.get("context_window")
    window = int(window) if isinstance(window, (int, float)) and window > 0 else 0
    used = int(meta.get("last_context_tokens") or 0)
    remaining = max(window - used, 0) if window else 0
    history = []
    for f in folds:
        history.append({"op": "fold", "block": f.get("block"), "at": f.get("at"), "items": f.get("items"),
                        "tokens": f.get("tokens"), "chars": f.get("digest_chars"), "archive": f.get("archive"),
                        "hit": f.get("hit"), "baseline_hit": f.get("baseline_hit"),
                        "recovered": f.get("recovered"), "recovered_calls": f.get("recovered_calls")})
    for m in merges[-20:]:
        if isinstance(m, dict):
            history.append({"op": "merge", "block": m.get("block"), "at": m.get("at"), "items": m.get("items"),
                            "tokens": m.get("tokens"), "chars": m.get("digest_chars"),
                            "ids": m.get("merged") or m.get("ids") or [],
                            "archive": m.get("archive")})
    history = [h for h in history if h.get("block")]
    history.sort(key=lambda h: str(h.get("at") or ""))
    history = history[-HISTORY_ROWS:]
    try:
        alarmed = list(state.get("recovery_alarmed") or [])
        fresh = [f for f in folds if f.get("recovered") and (f.get("recovered_calls") or 0) > RECOVERY_ALARM_CALLS
                 and f.get("block") and f["block"] not in alarmed]
        if fresh:
            for f in fresh:
                fl._alarm(state, "slow_recovery",
                          "%s: cache hit back only after %s call(s)" % (f["block"], f["recovered_calls"]))
                alarmed.append(f["block"])
            state["recovery_alarmed"] = alarmed
            fl.save_state(directory, state)
    except Exception:  # noqa: BLE001 - an alarm must not break the panel
        pass
    try:
        alarms = fl.alarms_summary(state, limit=6)
    except Exception:  # noqa: BLE001 - an older state.json has no alarms
        alarms = {"total": 0, "by_kind": {}, "recent": [], "last": None}
    last_call = rows[-1] if rows else None
    hit = float(last_call["hit"]) if last_call else None
    cache = {"state": ("warm" if hit is not None and hit >= WARM_HIT else
                       "cool" if hit is not None and hit >= COOL_HIT else "cold"),
             "hit": hit, "calls": len(rows), "at": last_call["ts"] if last_call else None}
    try:
        _, items = fl.load_transcript(fl.transcript_path(directory))
    except Exception:  # noqa: BLE001
        items = []
    present = [fl.block_id(it) for it in items if fl.is_block(it)]
    tok_by_fold = {f.get("block"): int(f.get("tokens") or 0) for f in fold_list}
    merged_by = {m.get("block"): list(m.get("merged") or m.get("ids") or []) for m in merges if isinstance(m, dict)}
    folded_tokens = 0
    for bid in present:
        if bid in tok_by_fold:
            folded_tokens += tok_by_fold[bid]
        elif bid in merged_by:
            folded_tokens += sum(tok_by_fold.get(x, 0) for x in merged_by[bid])
    cpt = float(cfg.get("chars_per_token") or 4.0) or 4.0
    stack_tokens = int(round(sum(fl.item_chars(it) for it in items if fl.is_block(it)) / cpt))
    saved = max(folded_tokens - stack_tokens, 0)
    compaction_est = int(round(folded_tokens * COMPACTION_KEEP_PCT / 100.0))
    savings = {"folded_tokens": folded_tokens, "stack_tokens": stack_tokens, "saved_tokens": saved,
               "saved_pct": round(100.0 * saved / folded_tokens, 1) if folded_tokens else 0.0,
               "compaction_est_tokens": compaction_est,
               "vs_compaction_tokens": (compaction_est - stack_tokens) if folded_tokens else 0}
    try:
        health = fl.block_health(directory)
    except Exception:  # noqa: BLE001 - health must not break the panel
        health = {"ok": True, "problems": []}
    series = [{"n": i + 1, "turn": r["turn"], "hit": r["hit"], "input": r["input"], "cached": r["cached"],
               "mark": "fold" if (i + 1) in marks else None} for i, r in enumerate(rows)][-SERIES_CALLS:]
    return {
        "ok": True, "session": directory.name, "enabled": bool(cfg.get("enabled", True)),
        "muted": fl.disabled(directory), "folds": len(folds), "merges": len(merges),
        "gate_blocks": int(state.get("gate_blocks") or 0), "budget_tokens": int(cfg.get("budget_tokens") or 0),
        "turn": int(meta.get("turn") or 0), "model_calls": len(rows),
        "context": {"used": used, "window": window, "remaining": remaining,
                    "pct_left": round(100.0 * remaining / window, 1) if window else None},
        "last_fold": folds[-1] if folds else None, "fold_list": folds,
        "series": series,
        "series_total": len(rows),
        "history": history, "alarms": alarms, "health": health,
        "cache": cache, "savings": savings,
    }
