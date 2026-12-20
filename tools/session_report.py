#!/usr/bin/env python3
"""Read a FreeHand session's journal and fold state and write with/without-fold sheets.

Usage:  python tools/session_report.py <session dir> <out dir>

Writes into <out dir>:
  model-calls.csv  one row per model call: tokens in, cached, hit %, output, cost,
                   and the estimated input the same call would have sent if nothing
                   had ever been folded (the folded raw tokens stay in the prefix).
  folds.csv        one row per fold: items, raw tokens, digest tokens, kept tokens.
  summary.csv      the headline numbers used in docs/BENCHMARKS.md.

Standard library only. The without-fold input is an estimate: it adds back, for
every fold that happened before the call, (raw tokens - digest tokens - index tokens).
Merges are ignored (they only make the with-fold stack smaller). The without-fold
cost charges those extra prefix tokens at the cached-input price fitted from the
journal itself (least squares over cached / uncached / output tokens); the
uncached price gives an upper bound.
"""
import bisect
import csv
import datetime
import json
import pathlib
import sys


def epoch(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def load(session):
    s = pathlib.Path(session)
    state = json.loads((s / "folds" / "state.json").read_text(encoding="utf-8"))
    calls = []
    for line in (s / "log" / "journal.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if "input_tokens" in row and row.get("cost_usd") is not None:
            calls.append(row)
    return state, calls


def lstsq3(rows):
    """Solve a 3x3 normal equations system without numpy."""
    ata = [[0.0] * 3 for _ in range(3)]
    atb = [0.0] * 3
    for a, b in rows:
        for i in range(3):
            atb[i] += a[i] * b
            for j in range(3):
                ata[i][j] += a[i] * a[j]
    m = [ata[i] + [atb[i]] for i in range(3)]
    for i in range(3):
        piv = max(range(i, 3), key=lambda r: abs(m[r][i]))
        m[i], m[piv] = m[piv], m[i]
        if abs(m[i][i]) < 1e-18:
            return None
        for r in range(3):
            if r == i:
                continue
            k = m[r][i] / m[i][i]
            for c in range(i, 4):
                m[r][c] -= k * m[i][c]
    return [m[i][3] / m[i][i] for i in range(3)]


def digest_tokens(f):
    return ((f.get("digest_chars") or 0) + (f.get("index_chars") or 0)) / 4.0


def main(argv):
    if len(argv) != 3:
        print(__doc__.strip().splitlines()[2])
        return 2
    session, out = pathlib.Path(argv[1]), pathlib.Path(argv[2])
    out.mkdir(parents=True, exist_ok=True)
    state, calls = load(session)

    folds = sorted(state.get("folds", []), key=lambda f: f["at"])
    events = sorted((epoch(f["at"]), f["tokens"] - digest_tokens(f)) for f in folds)
    stamps, running, total = [], [], 0.0
    for t, gain in events:
        total += gain
        stamps.append(t)
        running.append(total)

    fits = []
    for c in calls:
        cached = c["cached_tokens"]
        fits.append(([cached, c["input_tokens"] - cached, c["output_tokens"]], c["cost_usd"]))
    price = lstsq3(fits) or [1.0 / 1e6] * 3
    p_cached, p_uncached, p_out = price

    rows, total_cost, total_without, total_without_unc = [], 0.0, 0.0, 0.0
    over_window = 0
    first_over = None
    window = 256000
    for n, c in enumerate(calls, 1):
        i = bisect.bisect_right(stamps, c["ts"])
        extra = running[i - 1] if i else 0.0
        est_without = c["input_tokens"] + extra
        if est_without > window:
            over_window += 1
            if first_over is None:
                first_over = n
        total_cost += c["cost_usd"]
        total_without += c["cost_usd"] + extra * p_cached
        total_without_unc += c["cost_usd"] + extra * p_uncached
        rows.append({
            "call": n,
            "ts": datetime.datetime.fromtimestamp(c["ts"], datetime.timezone.utc)
            .strftime("%Y-%m-%dT%H:%M:%SZ"),
            "turn": c.get("turn"),
            "model": c.get("model", ""),
            "input": c["input_tokens"],
            "cached": c["cached_tokens"],
            "hit_pct": round(100.0 * c["cached_tokens"] / max(c["input_tokens"], 1), 1),
            "output": c["output_tokens"],
            "cost_usd": round(c["cost_usd"], 6),
            "folds_done": i,
            "est_input_without_fold": int(round(est_without)),
            "est_cost_without_fold_usd": round(c["cost_usd"] + extra * p_cached, 6),
        })

    with open(out / "model-calls.csv", "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    with open(out / "folds.csv", "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["block", "at", "items", "raw_chars", "raw_tokens", "digest_chars",
                    "index_chars", "digest_tokens_est", "saved_tokens", "archive"])
        for f in folds:
            dt = digest_tokens(f)
            w.writerow([f["block"], f["at"], f.get("items"), f.get("chars"), f["tokens"],
                        f.get("digest_chars"), f.get("index_chars") or 0,
                        round(dt), round(f["tokens"] - dt), f.get("archive", "")])

    last = rows[-1]
    max_without = max(r["est_input_without_fold"] for r in rows)
    peak_actual = max(r["input"] for r in rows)
    mean_hit = sum(r["hit_pct"] for r in rows) / len(rows)
    raw_tokens = sum(f["tokens"] for f in folds)
    digest_toks = sum(digest_tokens(f) for f in folds)
    stack = state.get("merges") and last["input"] or last["input"]
    summary = [
        ("model_calls", len(rows)),
        ("span_hours", round((calls[-1]["ts"] - calls[0]["ts"]) / 3600.0, 2)),
        ("folds", len(folds)),
        ("merges", len(state.get("merges", []))),
        ("raw_tokens_folded", raw_tokens),
        ("digest_tokens_written_est", round(digest_toks)),
        ("folded_tokens_saved_net", round(raw_tokens - digest_toks)),
        ("input_tokens_last_call_with_fold", last["input"]),
        ("input_tokens_last_call_without_fold_est", last["est_input_without_fold"]),
        ("input_tokens_peak_with_fold", peak_actual),
        ("input_tokens_peak_without_fold_est", max_without),
        ("mean_input_with_fold", round(sum(r["input"] for r in rows) / len(rows))),
        ("mean_input_without_fold_est", round(sum(r["est_input_without_fold"] for r in rows) / len(rows))),
        ("mean_cache_hit_pct", round(mean_hit, 1)),
        ("last_cache_hit_pct", last["hit_pct"]),
        ("calls_over_256k_context_without_fold", over_window),
        ("first_call_over_256k_without_fold", first_over or 0),
        ("cost_usd_with_fold", round(total_cost, 4)),
        ("cost_usd_without_fold_est_cached", round(total_without, 4)),
        ("cost_usd_without_fold_est_uncached", round(total_without_unc, 4)),
        ("fitted_cached_usd_per_million", round(p_cached * 1e6, 4)),
        ("fitted_uncached_usd_per_million", round(p_uncached * 1e6, 4)),
        ("fitted_output_usd_per_million", round(p_out * 1e6, 4)),
    ]
    with open(out / "summary.csv", "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["metric", "value"])
        w.writerows(summary)
    for k, v in summary:
        print("%-44s %s" % (k, v))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
